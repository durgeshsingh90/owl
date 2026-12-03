"""What a change request holds, and how Smart IT's form is found (the field map).

Both are validated here, before any browser opens: a change with a missing summary or an end
before its start never reaches Smart IT, and a field map with a typo fails at save, not mid-run.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Helix ITSM's own option lists. Smart IT shows exactly these texts, so the runner can pick them.
CLASSES = ("Normal", "Standard", "Emergency", "Expedited", "Latent", "No Impact")
IMPACTS = ("1-Extensive/Widespread", "2-Significant/Large", "3-Moderate/Limited", "4-Minor/Localized")
URGENCIES = ("1-Critical", "2-High", "3-Medium", "4-Low")
RISKS = ("Risk Level 1", "Risk Level 2", "Risk Level 3", "Risk Level 4", "Risk Level 5")
KINDS = ("text", "textarea", "select", "typeahead", "date", "checkbox")

DEFAULT_FIELD_MAP = Path(__file__).with_name("fields.json")


class ExtraField(BaseModel):
    """A field the standard form does not cover (team-specific). Found by its label."""

    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=200)
    value: str = Field(default="", max_length=20000)
    kind: Literal[KINDS] = "text"


class ChangeRequest(BaseModel):
    """One change, as filled in OWL. Empty optional fields are left untouched in Smart IT."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    template: str = Field(default="", max_length=254)
    summary: str = Field(min_length=1, max_length=100)  # Helix's Summary holds 100 characters
    notes: str = Field(default="", max_length=30000)
    change_class: Literal[("",) + CLASSES] = "Normal"
    impact: Literal[("",) + IMPACTS] = "4-Minor/Localized"
    urgency: Literal[("",) + URGENCIES] = "4-Low"
    risk_level: Literal[("",) + RISKS] = ""
    reason: str = Field(default="", max_length=254)
    service: str = Field(default="", max_length=254)
    cis: list[str] = Field(default_factory=list, max_length=50)
    coordinator_group: str = Field(default="", max_length=254)
    coordinator: str = Field(default="", max_length=254)
    manager_group: str = Field(default="", max_length=254)
    manager: str = Field(default="", max_length=254)
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None
    implementation_plan: str = Field(default="", max_length=30000)
    test_plan: str = Field(default="", max_length=30000)
    backout_plan: str = Field(default="", max_length=30000)
    extra: list[ExtraField] = Field(default_factory=list, max_length=40)

    @field_validator("cis")
    @classmethod
    def clean_cis(cls, value):
        seen, out = set(), []
        for ci in (v.strip() for v in value):
            if ci and ci.lower() not in seen:
                seen.add(ci.lower())
                out.append(ci)
        return out

    @field_validator("scheduled_start", "scheduled_end")
    @classmethod
    def no_timezone(cls, value):
        # Smart IT takes the wall-clock time in the user's own profile time zone; an offset
        # here would be silently dropped there, so it is refused instead.
        if value is not None and value.tzinfo is not None:
            raise ValueError("Give the local time without a time zone (Smart IT uses your profile's zone).")
        return value

    @model_validator(mode="after")
    def schedule(self):
        if (self.scheduled_start is None) != (self.scheduled_end is None):
            raise ValueError("Give both the scheduled start and end, or neither.")
        if self.scheduled_start and self.scheduled_end <= self.scheduled_start:
            raise ValueError("The scheduled end must be after the scheduled start.")
        return self

    def values(self):
        """Request key -> value for the runner, without empty values (they are left alone)."""
        out = {}
        for key, value in self.model_dump(exclude={"extra"}).items():
            if value in ("", None, []):
                continue
            out[key] = value
        return out


# ------------------------------------------------------------------------------ field map


class Locator(BaseModel):
    """How to find one element. Exactly one strategy; labels and roles survive Smart IT's
    generated ids, so prefer them over css."""

    model_config = ConfigDict(extra="forbid")
    label: str | None = None
    placeholder: str | None = None
    role: str | None = None
    name: str | None = None  # the accessible name, with role
    text: str | None = None
    testid: str | None = None
    css: str | None = None
    exact: bool = True
    nth: int = Field(default=0, ge=0)
    within: str | None = None  # css of a section that holds it, when a label repeats

    @model_validator(mode="after")
    def one_strategy(self):
        chosen = [k for k in ("label", "placeholder", "role", "text", "testid", "css") if getattr(self, k)]
        if len(chosen) != 1:
            raise ValueError("Give exactly one of label, placeholder, role, text, testid or css.")
        if self.name and not self.role:
            raise ValueError("name goes with role.")
        return self


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # A request key fills that value; without one, the step is an action (open a tab, wait).
    field: str | None = None
    action: Literal["fill", "click", "wait"] = "fill"
    kind: Literal[KINDS] = "text"
    locator: Locator | None = None
    title: str = ""  # shown in OWL's progress; the field name when empty
    options_css: str | None = None  # where a dropdown's or typeahead's choices appear
    match: Literal["exact", "prefix", "contains"] = "exact"
    date_format: str | None = None
    verify: bool = True
    settle_ms: int = Field(default=0, ge=0, le=30000)
    screenshot: bool = False

    @model_validator(mode="after")
    def complete(self):
        if self.action in ("fill", "click") and self.locator is None:
            raise ValueError(f"A {self.action} step needs a locator.")
        if self.action == "fill" and not self.field:
            raise ValueError("A fill step needs the request field it fills.")
        if self.field and self.field not in ChangeRequest.model_fields:
            raise ValueError(f"Unknown request field {self.field!r}.")
        return self

    def label(self):
        return self.title or (self.field or self.action).replace("_", " ")


class FieldMap(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    # False until someone has run it against the real form and confirmed every field.
    verified: bool = False
    # Visible once the create form has loaded (and so after sign-in).
    ready: Locator
    steps: list[Step] = Field(max_length=200)
    save: Locator | None = None
    # Text that shows the change was saved; the first match is the change id.
    saved_pattern: str = r"CRQ\d{6,15}"
    options_css: str = (
        "[role=option], [role=listbox] li, .ui-select-choices-row, .typeahead li, .dropdown-menu li"
    )
    date_format: str = "%m/%d/%Y %I:%M %p"

    @field_validator("url")
    @classmethod
    def http_url(cls, value):
        if not re.match(r"^https?://[^/\s]+", value):
            raise ValueError("Use the full https:// address of the create-change page.")
        return value

    @field_validator("saved_pattern")
    @classmethod
    def regex(cls, value):
        re.compile(value)
        return value

    def unmapped(self, request: ChangeRequest):
        """Request fields that have a value but no step to fill them. A run with any is
        refused: silently dropping a value would raise a change different from the form."""
        mapped = {s.field for s in self.steps if s.action == "fill"}
        return sorted(k for k in request.values() if k not in mapped)


def load_field_map(path: Path | None = None) -> FieldMap:
    return FieldMap.model_validate(json.loads((path or DEFAULT_FIELD_MAP).read_text(encoding="utf-8")))
