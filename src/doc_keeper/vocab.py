"""Domain vocabulary shared by extraction, the UI and the Paperless bootstrap.

One list of document types, tags and custom fields so the model's choices, the Paperless taxonomy
and the filters in the app can never disagree. Add a type here and the bootstrap creates it in
Paperless on the next run.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DocType:
    slug: str
    label: str
    group: str
    # True when documents of this type usually carry an expiry or renewal date worth tracking.
    expires: bool = False


DOC_TYPES: tuple[DocType, ...] = (
    DocType("receipt", "Receipt", "Purchases"),
    DocType("invoice", "Bill / Invoice", "Purchases"),
    DocType("manual", "Manual", "Purchases"),
    DocType("warranty", "Warranty", "Purchases", expires=True),
    DocType("drivers_license", "Driver's License", "Identity", expires=True),
    DocType("passport", "Passport", "Identity", expires=True),
    DocType("id_card", "ID Card", "Identity", expires=True),
    DocType("birth_certificate", "Birth Certificate", "Identity"),
    DocType("social_security_card", "Social Security Card", "Identity"),
    DocType("tax_form", "Tax Form", "Taxes"),
    DocType("tax_return", "Tax Return", "Taxes"),
    DocType("insurance_policy", "Insurance Policy", "Insurance", expires=True),
    DocType("insurance_card", "Insurance Card", "Insurance", expires=True),
    DocType("insurance_claim", "Insurance Claim / EOB", "Insurance"),
    DocType("medical", "Medical Record", "Health"),
    DocType("vehicle_title", "Vehicle Title", "Vehicles"),
    DocType("vehicle_registration", "Vehicle Registration", "Vehicles", expires=True),
    DocType("deed", "Property Deed", "Home"),
    DocType("mortgage", "Mortgage / Loan", "Home"),
    DocType("lease", "Lease", "Home", expires=True),
    DocType("bank_statement", "Bank Statement", "Finance"),
    DocType("pay_stub", "Pay Stub", "Finance"),
    DocType("contract", "Contract / Agreement", "Legal", expires=True),
    DocType("certificate", "Certificate / Diploma", "Legal", expires=True),
    DocType("letter", "Letter / Notice", "Other"),
    DocType("other", "Other", "Other"),
)

DOC_TYPE_BY_SLUG: dict[str, DocType] = {t.slug: t for t in DOC_TYPES}
DOC_TYPE_BY_LABEL: dict[str, DocType] = {t.label.lower(): t for t in DOC_TYPES}


def doc_type_for(value: str | None) -> DocType:
    """Resolve a slug or label (any case) to a DocType, falling back to 'other'."""
    if not value:
        return DOC_TYPE_BY_SLUG["other"]
    key = value.strip().lower()
    return DOC_TYPE_BY_SLUG.get(key) or DOC_TYPE_BY_LABEL.get(key) or DOC_TYPE_BY_SLUG["other"]


def type_label(slug: str | None) -> str:
    """Display label for a document's type; "Document" when it has none yet."""
    return doc_type_for(slug).label if slug else "Document"


# Paperless tags Keeper manages. Person tags are "person:<Name>".
TAG_INBOX = "inbox"
TAG_NEEDS_REVIEW = "needs-review"
SYSTEM_TAGS: tuple[str, ...] = (TAG_INBOX, TAG_NEEDS_REVIEW)
PERSON_TAG_PREFIX = "person:"


@dataclass(frozen=True)
class CustomFieldSpec:
    key: str  # Keeper's name
    label: str  # name shown in Paperless
    data_type: str  # Paperless CustomField.FieldDataType value


CUSTOM_FIELDS: tuple[CustomFieldSpec, ...] = (
    CustomFieldSpec("expires_on", "Expires", "date"),
    CustomFieldSpec("issued_on", "Issued", "date"),
    CustomFieldSpec("amount", "Amount", "monetary"),
    CustomFieldSpec("doc_number", "Number", "string"),
    CustomFieldSpec("keeper_link", "Open in Keeper", "url"),
)
CUSTOM_FIELD_BY_KEY: dict[str, CustomFieldSpec] = {f.key: f for f in CUSTOM_FIELDS}

# Which identifier becomes a document's headline Number (custom field doc_number), best first.
# "other" identifiers are too vague for it.
IDENTIFIER_PRIORITY: tuple[str, ...] = (
    "license_number",
    "passport_number",
    "policy_number",
    "member_id",
    "vin",
    "serial_number",
    "order_number",
    "account_last4",
    "model_number",
)
