"""UC-10 (user authenticated access): the "FirewallReviewForm" sheet. An AD group reaches an AWS API endpoint (a .sep
record) on 443/TCP. The project gives the AD group and the .sep record per environment; the destination IPs are what
nslookup returns for that record."""
import re
import subprocess

from app.bmchelix import catalog

PORT = "443"
PROTOCOL = "TCP"
SHEET = "FirewallReviewForm"


def parse_nslookup(text):
    """The addresses nslookup answered for the name (not the DNS server's own address), in the order given."""
    addresses, answer = [], False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("Name:"):
            answer = True
        elif answer and s.startswith(("Address:", "Addresses:")):
            value = s.split(":", 1)[1].strip()
            if value:
                addresses.append(value)
        elif answer and line[:1].isspace() and re.fullmatch(r"[0-9A-Fa-f:.]+", s):
            addresses.append(s)  # Windows lists further addresses on their own lines
    return [a for a in dict.fromkeys(addresses) if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", a)]


def _cache():
    from app.bmchelix import store

    try:
        value = store.settings().get("uaa_ips")
    except Exception:  # noqa: BLE001
        return {}
    return value if isinstance(value, dict) else {}


def cached(name):
    """(addresses, problem) from the last successful nslookup of this record; no lookup is run."""
    ips = _cache().get(name) or []
    return (list(ips), "") if ips else ([], f"{name} has not been resolved yet: press Refresh IPs.")


def refresh(name):
    """Run nslookup now and keep the answer when there is one, so the page and the Excel have it from then on."""
    from app.bmchelix import store

    ips, problem = lookup_now(name)
    if ips:
        cache = {k: v for k, v in _cache().items() if isinstance(v, list)}
        cache[name] = ips
        store.save_settings({"uaa_ips": cache})
    return ips, problem


def resolve(name):
    """What the Excel uses: the remembered answer, else a lookup now."""
    ips, problem = cached(name)
    return (ips, "") if ips else refresh(name)


def lookup_now(name):
    """(addresses, problem) for a record name, by nslookup on the machine OWL runs on."""
    try:
        p = subprocess.run(["nslookup", name], capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        return [], "nslookup is not available on this machine."
    except subprocess.TimeoutExpired:
        return [], f"nslookup {name} timed out."
    ips = parse_nslookup(p.stdout + p.stderr)
    return ips, "" if ips else f"nslookup returned no address for {name}; run OWL on a machine that resolves .sep names."


def pick(project, env, lookup=None):
    lookup = lookup or resolve
    mine = (project.get("uaa") or {}).get(env) or {}
    group, sep = str(mine.get("ad_group", "")).strip(), str(mine.get("sep", "")).strip().rstrip(".")
    notes = []
    if not group:
        notes.append("No AD group for this environment; add it under User authenticated access on the project.")
    ips = []
    if not sep:
        notes.append("No destination .sep record for this environment; add it under User authenticated access on the project.")
    else:
        ips, problem = lookup(sep)
        if problem:
            notes.append(problem)
    product = str(project.get("product_name") or "").strip()
    label = catalog.ENV_LABELS.get(env, env)
    return {"ad_group": group, "description": f"{product} FW AD Group" if product else "", "destination": sep, "ips": ips,
            "port": PORT, "protocol": PROTOCOL, "notes_text": f"{product} AD group to {label} AWS API end point" if product else "", "notes": notes}


def build(project, env, lookup=None):
    """(workbook, expected cells): the firewall review form: the empty Connectivity Additions table and the filled User Authenticated Access."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    v = pick(project, env, lookup)
    dash = lambda x: x if str(x or "").strip() else "-"  # noqa: E731
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    for col, width in zip("ABCDEFG", (30, 36, 48, 22, 18, 14, 50)):
        ws.column_dimensions[col].width = width
    thin = Side(style="thin")
    grey = PatternFill("solid", fgColor="D9D9D9")
    expected = {}
    ws.merge_cells("A1:G1")
    ws["A1"] = "Format Check"
    ws["A1"].font = Font(bold=True, size=24, name="Arial")
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 40

    def band(row, text, color):
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=7)
        ws.cell(row, 1, text).font = Font(bold=True, size=20, color="FFFFFF" if color == "4472C4" else "000000", name="Arial")
        for c in range(1, 8):
            ws.cell(row, c).fill = PatternFill("solid", fgColor=color)
        ws.row_dimensions[row].height = 30

    def header(row, names):
        for c, name in enumerate(names, 1):
            cell = ws.cell(row, c, name)
            cell.font = Font(bold=True, size=11, name="Arial")
            cell.fill = grey
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)

    band(2, "Connectivity Additions", "4472C4")
    header(3, ["Source Name *", "Source IP *", "Destination Name *", "Destination IP *", "Destination Port *", "Protocol *", "Notes"])
    for r in range(4, 16):  # empty rows to fill in by hand
        for c in range(1, 8):
            ws.cell(r, c).border = Border(left=thin, right=thin, top=thin, bottom=thin)
    band(16, "User Authenticated Access", "4CC35A")
    header(17, ["AD User Group Name", "", "Destination Name", "Destination IP", "Destination Port", "Protocol", "Notes"])
    row = 18
    ips = "\n".join(v["ips"]) or "-"
    values = [dash(v["ad_group"]), dash(v["description"]), dash(v["destination"]), ips, v["port"], v["protocol"], dash(v["notes_text"])]
    for c, val in enumerate(values, 1):
        cell = ws.cell(row, c, val)
        cell.number_format = "@"
        cell.font = Font(size=11, name="Arial")
        cell.alignment = Alignment(horizontal="center" if c in (2, 5) else "left", vertical="center", wrap_text=True)
        cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
        expected[(SHEET, cell.coordinate)] = val
    ws.row_dimensions[row].height = 18 * max(1, len(v["ips"]))
    for r in range(19, 24):
        for c in range(1, 8):
            ws.cell(r, c).border = Border(left=thin, right=thin, top=thin, bottom=thin)
    # The third part of the form, raised together with the other two: connectivity being removed. Empty until it is filled in.
    band(25, "Connectivity Decom / Removals", "E06666")
    header(26, ["Source Name *", "Source IP *", "Destination Name *", "Destination IP *", "Destination Port *", "Protocol *", "Notes"])
    for r in range(27, 39):
        for c in range(1, 8):
            ws.cell(r, c).border = Border(left=thin, right=thin, top=thin, bottom=thin)
    row = 40
    try:  # the Egress section: the EKS egress sheet of the project, in the same workbook
        from app.bmchelix import eksegress

        _, more = eksegress.build(project, env, into=wb)
        expected.update(more)
    except Exception as error:  # noqa: BLE001
        v["notes"].append(f"Egress section could not be built: {error}")
    for n in v["notes"]:
        ws.cell(row, 1, f"Note: {n}").font = Font(italic=True, color="9C0006")
        row += 1
    return wb, expected
