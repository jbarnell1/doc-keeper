"""Name-to-id mapping for Paperless tags, document types, correspondents and custom fields.

Paperless ids are looked up by name on demand (case-insensitive) and created when missing, so the
owner can rename or reorganize things in the Paperless UI without breaking Keeper. Results are
cached per process; a miss refreshes the cache once before creating, so two processes racing to
create the same name end up sharing one object.
"""

from __future__ import annotations

from rapidfuzz import fuzz, process

from doc_keeper import vocab
from doc_keeper.paperless.client import NamedKind, PaperlessClient, PaperlessError


class Taxonomy:
    def __init__(self, client: PaperlessClient) -> None:
        self._client = client
        self._named: dict[NamedKind, dict[str, int]] = {}  # lowercased name -> id
        self._names: dict[NamedKind, dict[int, str]] = {}  # id -> name as written in the vault
        self._fields: dict[str, int] | None = None

    # -- named objects ------------------------------------------------------------------------

    def _load(self, kind: NamedKind) -> dict[str, int]:
        found = self._client.list_named(kind)
        self._named[kind] = {n.name.lower(): n.id for n in found}
        self._names[kind] = {n.id: n.name for n in found}
        return self._named[kind]

    def ensure(self, kind: NamedKind, name: str) -> int:
        key = name.strip().lower()
        cache = self._named.get(kind) or self._load(kind)
        if key in cache:
            return cache[key]
        cache = self._load(kind)  # someone may have created it since we cached
        if key in cache:
            return cache[key]
        try:
            created = self._client.create_named(kind, name.strip())
        except PaperlessError as exc:
            if exc.status != 400:  # 400 = name already exists (lost a race); anything else is real
                raise
            cache = self._load(kind)
            if key in cache:
                return cache[key]
            raise
        cache[key] = created.id
        self._names.setdefault(kind, {})[created.id] = created.name
        return created.id

    def name_of(self, kind: NamedKind, object_id: int | None) -> str | None:
        """The name as written in the vault ("The Home Depot", not "the home depot")."""
        if object_id is None:
            return None
        if object_id not in self._names.get(kind, {}):
            self._load(kind)
        return self._names.get(kind, {}).get(object_id)

    def tag(self, name: str) -> int:
        return self.ensure("tags", name)

    def person_tag(self, person_name: str) -> int:
        return self.ensure("tags", f"{vocab.PERSON_TAG_PREFIX}{person_name}")

    def document_type(self, slug: str) -> int:
        return self.ensure("document_types", vocab.doc_type_for(slug).label)

    def correspondent(self, name: str) -> int:
        return self.ensure("correspondents", name)

    def match_correspondent(self, name: str, threshold: int = 90) -> str:
        """An existing correspondent name that means the same organization ("The Home Depot" vs
        "Home Depot #3901"), or ``name`` unchanged when nothing is close enough."""
        cache = self._named.get("correspondents") or self._load("correspondents")
        if not cache:
            return name
        best = process.extractOne(name.lower(), list(cache), scorer=fuzz.token_set_ratio)
        if not best or best[1] < threshold:
            return name
        return self._names.get("correspondents", {}).get(cache[best[0]], best[0])

    def doc_type_slug(self, document_type_id: int | None) -> str | None:
        label = self.name_of("document_types", document_type_id)
        return vocab.doc_type_for(label).slug if label else None

    # -- custom fields ------------------------------------------------------------------------

    def custom_field(self, key: str) -> int:
        """Paperless id of a Keeper custom field (see vocab.CUSTOM_FIELDS), created if missing."""
        spec = vocab.CUSTOM_FIELD_BY_KEY[key]
        label = spec.label.lower()
        if self._fields is None or label not in self._fields:
            self._fields = {f.name.lower(): f.id for f in self._client.list_custom_fields()}
        if label not in self._fields:
            self._fields[label] = self._client.create_custom_field(spec.label, spec.data_type).id
        return self._fields[label]

    # -- bootstrap ----------------------------------------------------------------------------

    def bootstrap(self) -> dict[str, int]:
        """Create every type, system tag and custom field Keeper uses. Idempotent."""
        created = {"document_types": 0, "tags": 0, "custom_fields": 0}
        before = {k: len(self._load(k)) for k in ("document_types", "tags")}
        for doc_type in vocab.DOC_TYPES:
            self.document_type(doc_type.slug)
        for tag in vocab.SYSTEM_TAGS:
            self.tag(tag)
        fields_before = len(self._client.list_custom_fields())
        for spec in vocab.CUSTOM_FIELDS:
            self.custom_field(spec.key)
        created["document_types"] = len(self._load("document_types")) - before["document_types"]
        created["tags"] = len(self._load("tags")) - before["tags"]
        created["custom_fields"] = len(self._client.list_custom_fields()) - fields_before
        return created
