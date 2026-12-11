"""OWL's AWS access with boto3: no `aws` CLI processes.

Sign-in uses the AWS IAM Identity Center (SSO) token the AWS CLI also keeps in ~/.aws/sso/cache, so a login done here is a
login for the CLI and the other way round. Per profile:

    token (cache)  ->  sso.get_role_credentials  ->  temporary keys  ->  boto3 clients (verify=False when asked)

Because the SSO calls are made with an explicit token and verify=False, the corporate-proxy "self-signed certificate in
certificate chain" error of the CLI's own credential fetch cannot happen.

This file stands alone (the sync script and the OWL backend both import it); it needs boto3 and nothing else of OWL.
"""
from __future__ import annotations

import configparser
import hashlib
import json
import os
import re
import threading
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError, ClientError
except ImportError as e:  # a clear message instead of a stack trace in the login window
    raise SystemExit("boto3 is not installed here. Install it once: pip install boto3") from e

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:  # noqa: BLE001
    pass

SCOPES = ["sso:account:access"]
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
REFRESH_GRANT = "refresh_token"
EARLY = 300  # seconds before the end at which keys or a token count as ended


class AwsError(Exception):
    """An AWS call that failed: code is the AWS error code (AccessDenied, Throttling, ...) or Timeout, TokenExpired, ..."""

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class NotSignedIn(AwsError):
    def __init__(self, message="Not signed in."):
        super().__init__("TokenExpired", message)


# ---------------------------------------------------------------------------- settings and config files

def config_path() -> Path:
    return Path(os.environ.get("OWL_AWS_CONFIG") or os.environ.get("AWS_CONFIG_FILE") or Path.home() / ".aws" / "config")


def cache_dir() -> Path:
    return Path(os.environ.get("OWL_AWS_SSO_CACHE") or Path.home() / ".aws" / "sso" / "cache")


def client_file() -> Path:
    """Our own registration with IAM Identity Center. Not in the CLI's cache folder: that folder is read by tools that
    take its newest file for a token."""
    return Path(os.environ.get("OWL_AWS_CLIENT_FILE") or Path.home() / ".aws" / "owl-sso-client.json")


def _parser():
    parser = configparser.RawConfigParser(strict=False, interpolation=None)
    try:
        parser.read(config_path(), encoding="utf-8-sig")
    except (configparser.Error, OSError, UnicodeDecodeError):
        pass
    return parser


def profile_info(profile: str) -> dict:
    """What ~/.aws/config says about a profile, with its sso-session section merged in."""
    parser = _parser()
    section = f"profile {profile}" if parser.has_section(f"profile {profile}") else profile
    if not parser.has_section(section):
        raise AwsError("ProfileNotFound", f"The config profile ({profile}) could not be found in {config_path()}")
    info = {k.lower(): v.strip() for k, v in parser.items(section)}
    session = info.get("sso_session")
    if session and parser.has_section(f"sso-session {session}"):
        for k, v in parser.items(f"sso-session {session}"):
            info.setdefault(k.lower(), v.strip())
    info["name"] = profile
    return info


def sso_profiles() -> list[str]:
    parser = _parser()
    return [s.split(None, 1)[1] for s in parser.sections()
            if s.startswith("profile ") and (parser.has_option(s, "sso_account_id") or parser.has_option(s, "sso_session"))]


def settings_of(settings=None) -> dict:
    s = settings or {}
    return {"verify": bool(s.get("verify_ssl", False)), "connect": s.get("connect_timeout", 15), "read": s.get("read_timeout", 60),
            "attempts": 10}


# ---------------------------------------------------------------------------- the SSO token

def _key(info) -> str:
    return info.get("sso_session") or info.get("sso_start_url", "").strip()


def token_file(info) -> Path:
    return cache_dir() / (hashlib.sha1(_key(info).encode("utf-8")).hexdigest() + ".json")


def _when(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _read_token(info):
    try:
        return json.loads(token_file(info).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _FRESH.get(str(token_file(info)))  # unreadable for a moment (being replaced): the last one we saved


def _valid(token, early=EARLY) -> bool:
    end = _when((token or {}).get("expiresAt"))
    return bool(token and token.get("accessToken") and end and end - _now() > timedelta(seconds=early))


def _sso_region(info) -> str:
    return info.get("sso_region") or "us-east-1"


def _client(service, region, verify, **extra):
    return boto3.client(service, region_name=region, verify=verify,
                        config=Config(connect_timeout=15, read_timeout=60, retries={"max_attempts": 3, "mode": "standard"}),
                        aws_access_key_id=extra.get("key"), aws_secret_access_key=extra.get("secret"), aws_session_token=extra.get("token"))


def _refresh(info, token, verify):
    """A token with a refresh token (SSO sessions) is renewed without the browser."""
    if not (token and token.get("refreshToken") and token.get("clientId") and token.get("clientSecret")):
        return None
    try:
        out = _client("sso-oidc", _sso_region(info), verify).create_token(
            grantType=REFRESH_GRANT, clientId=token["clientId"], clientSecret=token["clientSecret"], refreshToken=token["refreshToken"])
    except (ClientError, BotoCoreError):
        return None
    fresh = {**token, "accessToken": out["accessToken"], "expiresAt": _iso(_now() + timedelta(seconds=out["expiresIn"]))}
    if out.get("refreshToken"):
        fresh["refreshToken"] = out["refreshToken"]
    _write_token(info, fresh)
    return fresh


_TOKEN_LOCKS: dict = {}
_TOKEN_LOCKS_GUARD = threading.Lock()
_FRESH: dict = {}  # a renewed token kept in memory, for when the cache file cannot be written (another program holds it)


def _token_lock(info):
    key = str(token_file(info))
    with _TOKEN_LOCKS_GUARD:
        return _TOKEN_LOCKS.setdefault(key, threading.Lock())


def _write_token(info, token):
    """Saves the token where the AWS CLI keeps it. Many accounts share one file, so the temp name is unique and a
    replace that Windows refuses (WinError 32: the file is open elsewhere) is retried; if it still fails the renewed
    token stays in memory and the work goes on."""
    path = token_file(info)
    _FRESH[str(path)] = token
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(token), encoding="utf-8")
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(0.1 * (attempt + 1) ** 0.5)
    except OSError:
        pass
    try:
        tmp.unlink()
    except OSError:
        pass


def access_token(info, verify=False) -> str:
    """The profile's valid SSO access token; NotSignedIn when there is none and it cannot be renewed. One thread renews
    it for everyone who shares the file (a refresh token works once; two renewals at the same time spoil each other)."""
    token = _read_token(info)
    if _valid(token):
        return token["accessToken"]
    with _token_lock(info):
        for candidate in (_read_token(info), _FRESH.get(str(token_file(info)))):
            if _valid(candidate):
                return candidate["accessToken"]
        token = _refresh(info, _read_token(info) or token, verify)
        if _valid(token):
            return token["accessToken"]
    raise NotSignedIn(f"No valid SSO sign-in for {info.get('name', 'this profile')}: it has to log in.")


def session_ends(profile: str):
    """When the profile's SSO sign-in ends (UTC datetime), or None."""
    try:
        token = _read_token(profile_info(profile))
    except AwsError:
        return None
    return _when((token or {}).get("expiresAt"))


# ---------------------------------------------------------------------------- credentials of a profile

_creds, _creds_lock, _locks = {}, threading.Lock(), {}


def credentials(profile: str, verify=False, _depth=0) -> dict | None:
    """{key, secret, token, expires} for the profile (cached until shortly before they end), or None when the profile has
    no SSO or role setting of its own (static keys, credential_process: boto3's own chain then decides)."""
    with _creds_lock:
        lock = _locks.setdefault(profile, threading.Lock())
    with lock:
        cached = _creds.get(profile)
        if cached and cached["expires"] - time.time() > EARLY:
            return cached
        info = profile_info(profile)
        if info.get("sso_account_id") and info.get("sso_role_name"):
            token = access_token(info, verify)
            try:
                out = _client("sso", _sso_region(info), verify).get_role_credentials(
                    roleName=info["sso_role_name"], accountId=info["sso_account_id"], accessToken=token)["roleCredentials"]
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code", "")
                if code in ("UnauthorizedException", "ExpiredTokenException", "InvalidRequestException"):
                    raise NotSignedIn(f"The SSO sign-in of {profile} has ended: it has to log in.") from e
                raise AwsError(code or "SsoError", str(e)) from e
            except BotoCoreError as e:
                raise _wrap(e) from e
            fresh = {"key": out["accessKeyId"], "secret": out["secretAccessKey"], "token": out["sessionToken"],
                     "expires": out["expiration"] / 1000.0}
        elif info.get("role_arn") and info.get("source_profile") and _depth < 4:
            source = credentials(info["source_profile"], verify, _depth + 1)
            sts = _client("sts", info.get("region") or "us-east-1", verify, **(source or {}))
            args = {"RoleArn": info["role_arn"], "RoleSessionName": info.get("role_session_name") or "owl"}
            if info.get("external_id"):
                args["ExternalId"] = info["external_id"]
            try:
                out = sts.assume_role(**args)["Credentials"]
            except ClientError as e:
                raise AwsError(e.response.get("Error", {}).get("Code", "AssumeRoleError"), str(e)) from e
            fresh = {"key": out["AccessKeyId"], "secret": out["SecretAccessKey"], "token": out["SessionToken"],
                     "expires": out["Expiration"].timestamp()}
        else:
            return None
        _creds[profile] = fresh
        return fresh


def forget(profile=None):
    with _creds_lock:
        if profile:
            _creds.pop(profile, None)
        else:
            _creds.clear()


# ---------------------------------------------------------------------------- clients

_clients, _clients_lock = {}, threading.Lock()


def _wrap(e: Exception) -> AwsError:
    """A boto3/botocore exception as the error the callers know: its code, and the CLI-style message."""
    if isinstance(e, AwsError):
        return e
    if isinstance(e, ClientError):
        return AwsError(e.response.get("Error", {}).get("Code", "ClientError") or "ClientError", str(e))
    name = type(e).__name__
    text = str(e)
    if "Timeout" in name or "timed out" in text:
        return AwsError("Timeout", text)
    if "EndpointConnection" in name or "Could not connect" in text:
        return AwsError("EndpointConnectionError", text)
    if "NoCredentials" in name or "Token" in name or "UnauthorizedSSOToken" in name or "SSOTokenLoad" in name:
        return AwsError("TokenExpired", text)
    if "ProfileNotFound" in name:
        return AwsError("ProfileNotFound", text)
    return AwsError(name, text)


def client(profile: str, service: str, region: str | None = None, settings=None):
    """A cached boto3 client for the profile (thread safe; one per profile, service and region)."""
    cfg = settings_of(settings)
    region = region or profile_info(profile).get("region") or "us-east-1"
    creds = credentials(profile, cfg["verify"])
    key = (profile, service, region, creds["token"] if creds else "", cfg["connect"], cfg["read"], cfg["verify"])
    with _clients_lock:
        found = _clients.get(key)
        if found is not None:
            return found
    config = Config(connect_timeout=cfg["connect"], read_timeout=cfg["read"], max_pool_connections=200,
                    retries={"max_attempts": cfg["attempts"], "mode": "adaptive"})
    if creds:
        made = boto3.client(service, region_name=region, verify=cfg["verify"], config=config, aws_access_key_id=creds["key"],
                            aws_secret_access_key=creds["secret"], aws_session_token=creds["token"])
    else:
        made = boto3.Session(profile_name=profile).client(service, region_name=region, verify=cfg["verify"], config=config)
    with _clients_lock:
        _clients[key] = made
    return made


def identity(profile: str, settings=None) -> dict:
    """sts get-caller-identity: {Account, Arn, UserId}; AwsError when the profile cannot sign in."""
    try:
        return client(profile, "sts", settings=settings).get_caller_identity()
    except AwsError:
        raise
    except (ClientError, BotoCoreError) as e:
        raise _wrap(e) from e


def signed_in(profile: str, settings=None):
    """(True, "") or (False, why): the check the side bar, the login and the sync all use."""
    quick = {**(settings or {}), "connect_timeout": 8, "read_timeout": 20}  # a check must answer soon
    try:
        identity(profile, quick)
        return True, ""
    except AwsError as e:
        return False, e.message[:240]
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:240]


# ---------------------------------------------------------------------------- login (the device flow, no CLI)

def _registration(region, verify):
    path = client_file()
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    reg = saved.get(region)
    end = _when((reg or {}).get("registrationExpiresAt"))
    if reg and end and end - _now() > timedelta(days=1):
        return reg
    out = _client("sso-oidc", region, verify).register_client(clientName="owl", clientType="public", scopes=SCOPES)
    reg = {"clientId": out["clientId"], "clientSecret": out["clientSecret"],
           "registrationExpiresAt": _iso(datetime.fromtimestamp(out["clientSecretExpiresAt"], timezone.utc))}
    saved[region] = reg
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved), encoding="utf-8")
    return reg


class _Lock:
    """One browser approval per start URL, even when many sign-ins start at once (several OWL processes): the others wait
    and then find the token already there."""

    def __init__(self, info):
        self.path = cache_dir().parent / f"owl-login-{hashlib.sha1(_key(info).encode()).hexdigest()[:12]}.lock"

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + 600
        while True:
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > 420:  # a login that died
                        self.path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.time() > deadline:
                    raise AwsError("LoginBusy", "Another sign-in has been waiting for the browser for too long.")
                time.sleep(1)

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


def login(profile: str, settings=None, say=print, open_browser=True, wait=300) -> bool:
    """IAM Identity Center device sign-in for the profile's start URL, like `aws sso login`: opens the approval page in the
    browser and waits for it. Returns True when a valid token exists afterwards. An account that shares the start URL of a
    signed-in one needs no browser at all."""
    verify = settings_of(settings)["verify"]
    info = profile_info(profile)
    url, region = info.get("sso_start_url", "").strip(), _sso_region(info)
    if not url:
        raise AwsError("NoSsoProfile", f"{profile} has no sso_start_url (or sso_session) in {config_path()}; it cannot sign in with SSO.")
    if _valid(_read_token(info), 60 * 10):
        return True
    with _Lock(info):
        if _valid(_read_token(info), 60 * 10):  # another sign-in finished while this one waited
            say(f"Already signed in to {url}")
            return True
        reg = _registration(region, verify)
        oidc = _client("sso-oidc", region, verify)
        started = oidc.start_device_authorization(clientId=reg["clientId"], clientSecret=reg["clientSecret"], startUrl=url)
        link = started.get("verificationUriComplete") or started["verificationUri"]
        say(f"Approve the sign-in in your browser: {link}  (code {started['userCode']})")
        if open_browser:
            try:
                webbrowser.open(link)
            except Exception:  # noqa: BLE001 - the link is printed above
                pass
        interval = max(1, int(started.get("interval", 5)))
        end = time.time() + min(wait, int(started.get("expiresIn", wait)))
        while time.time() < end:
            time.sleep(interval)
            try:
                out = oidc.create_token(grantType=DEVICE_GRANT, deviceCode=started["deviceCode"],
                                        clientId=reg["clientId"], clientSecret=reg["clientSecret"])
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code", "")
                if code == "AuthorizationPendingException":
                    continue
                if code == "SlowDownException":
                    interval += 5
                    continue
                if code == "AccessDeniedException":
                    raise AwsError(code, "The sign-in was denied in the browser.") from e
                raise AwsError(code or "LoginError", str(e)) from e
            token = {"startUrl": url, "region": region, "accessToken": out["accessToken"],
                     "expiresAt": _iso(_now() + timedelta(seconds=out["expiresIn"])), "clientId": reg["clientId"],
                     "clientSecret": reg["clientSecret"], "registrationExpiresAt": reg["registrationExpiresAt"]}
            if out.get("refreshToken"):
                token["refreshToken"] = out["refreshToken"]
            _write_token(info, token)
            forget()
            say("Signed in.")
            return True
    raise AwsError("LoginTimeout", f"The browser approval did not arrive within {wait} s.")


# ---------------------------------------------------------------------------- all accounts of the sign-in

def list_sso_accounts(profile: str | None = None, settings=None) -> list[dict]:
    """Every account the signed-in user can reach: [{accountId, accountName, emailAddress}], as your list_accounts script."""
    verify = settings_of(settings)["verify"]
    name = profile or (sso_profiles() or [""])[0]
    info = profile_info(name)
    token = access_token(info, verify)
    sso = _client("sso", _sso_region(info), verify)
    out, params = [], {"accessToken": token}
    while True:
        page = sso.list_accounts(**params)
        out += page.get("accountList", [])
        if not page.get("nextToken"):
            return out
        params["nextToken"] = page["nextToken"]


# ---------------------------------------------------------------------------- the CLI-style command list, run with boto3
# aws_commands.json keeps commands the way the CLI takes them (["ec2", "describe-vpcs", "--filters", "Name=a,Values=b"]).
# call() runs one of them through boto3: the service and operation names, the options (shorthand syntax included) turned
# into parameters by the operation's own input shape, pages followed, and the JMESPath query applied.

SERVICE_ALIASES = {"s3api": "s3", "configservice": "config", "cognito-idp": "cognito-idp", "stepfunctions": "stepfunctions"}


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _scalar(shape, text):
    kind = shape.type_name
    if kind in ("integer", "long"):
        return int(text)
    if kind in ("float", "double"):
        return float(text)
    if kind == "boolean":
        return str(text).lower() in ("true", "1", "yes")
    return text


def _shorthand(shape, text):
    """Name=a,Values=b,c -> {"Name": "a", "Values": ["b", "c"]} (the CLI's shorthand for a structure)."""
    members = shape.members
    out, key = {}, None
    for part in text.split(","):
        if "=" in part:
            key, value = part.split("=", 1)
            out[key] = [value]
        elif key is not None:
            out[key].append(part)
    result = {}
    for k, values in out.items():
        member = members.get(k)
        if member is None:
            raise AwsError("ParamValidation", f"Unknown key {k} in {text}")
        result[k] = [_scalar(member.member, v) for v in values] if member.type_name == "list" else _scalar(member, values[0] if len(values) == 1 else ",".join(values))
    return result


def _coerce(shape, values):
    """The option's argument words -> the value of its parameter."""
    kind = shape.type_name
    if kind == "list":
        item = shape.member
        if item.type_name == "structure":
            return [_shorthand(item, v) if "=" in v else json.loads(v) for v in values]
        return [_scalar(item, v) for v in values]
    if kind == "structure":
        return _shorthand(shape, values[0]) if "=" in values[0] else json.loads(values[0])
    if kind == "boolean" and not values:
        return True
    return _scalar(shape, values[0])


# Options only the CLI has: a shortcut that sets other parameters.
CLI_SHORTCUTS = {("emr", "ListClusters", "--active"): {"ClusterStates": ["STARTING", "BOOTSTRAPPING", "RUNNING", "WAITING"]}}


def parse_args(model, options, service=""):
    """["--vpc-id", "vpc-1", "--filters", "Name=a,Values=b"] -> {"VpcId": "vpc-1", "Filters": [{...}]}"""
    extra = {}
    for shortcut in [o for o in options if (service, model.name, o) in CLI_SHORTCUTS]:
        extra.update(CLI_SHORTCUTS[(service, model.name, shortcut)])
        options = [o for o in options if o != shortcut]
    shape = model.input_shape
    members = {_norm(k): (k, v) for k, v in (shape.members.items() if shape else [])}
    params, i = {}, 0
    while i < len(options):
        flag = options[i]
        if not str(flag).startswith("--"):
            raise AwsError("ParamValidation", f"Unexpected argument {flag}")
        name, negate = flag[2:], False
        if _norm(name) not in members and name.startswith("no-") and _norm(name[3:]) in members:
            name, negate = name[3:], True
        if _norm(name) not in members:
            raise AwsError("ParamValidation", f"Unknown option {flag} for {model.name}")
        member, mshape = members[_norm(name)]
        i += 1
        values = []
        while i < len(options) and not str(options[i]).startswith("--"):
            values.append(options[i])
            i += 1
        params[member] = False if negate else _coerce(mshape, values)
    return {**params, **extra}


def _search(query, data):
    import jmespath
    return jmespath.search(query, data) if query else data


def call(profile: str, args, region=None, query=None, settings=None):
    """Run one CLI-style command ([service, operation, --option, value, ...]) with boto3 and return what the CLI would print
    (as parsed JSON), with the query applied. Pages are followed. Raises AwsError."""
    service, operation, options = args[0], args[1], list(args[2:])
    if service == "configure" and operation == "list-profiles":
        return [p["name"] for p in [{"name": n} for n in _parser_profiles()]]
    try:
        c = client(profile, SERVICE_ALIASES.get(service, service), region, settings)
        method = operation.replace("-", "_")
        model = c.meta.service_model.operation_model(c.meta.method_to_api_mapping[method])
        params = parse_args(model, options, service)
        if c.can_paginate(method):
            pages = list(c.get_paginator(method).paginate(**params))
            if query:
                found = [_search(query, page) for page in pages]
                if all(isinstance(f, list) for f in found if f is not None):
                    return [x for f in found if f for x in f]
                return next((f for f in found if f is not None), None)
            merged = dict(pages[0]) if pages else {}
            for page in pages[1:]:
                for k, v in page.items():
                    if isinstance(v, list) and isinstance(merged.get(k), list):
                        merged[k] = merged[k] + v
            return _clean(merged)
        return _clean(_search(query, getattr(c, method)(**params)))
    except AwsError:
        raise
    except (ClientError, BotoCoreError) as e:
        raise _wrap(e) from e


def _parser_profiles():
    return [s.split(None, 1)[1] for s in _parser().sections() if s.startswith("profile ")]


def _clean(value):
    """boto3 returns datetimes and bytes where the CLI prints text: the same text, and no ResponseMetadata."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if k != "ResponseMetadata"}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return value
