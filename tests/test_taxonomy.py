from __future__ import annotations

from doc_keeper import vocab
from doc_keeper.paperless.taxonomy import Taxonomy
from tests.fakes import FakePaperless


def test_bootstrap_creates_everything_once() -> None:
    server = FakePaperless()
    taxonomy = Taxonomy(server.client())
    first = taxonomy.bootstrap()
    assert first == {
        "document_types": len(vocab.DOC_TYPES),
        "tags": len(vocab.SYSTEM_TAGS),
        "custom_fields": len(vocab.CUSTOM_FIELDS),
    }
    assert Taxonomy(server.client()).bootstrap() == {
        "document_types": 0,
        "tags": 0,
        "custom_fields": 0,
    }


def test_names_match_case_insensitively_and_survive_races() -> None:
    server = FakePaperless()
    server.named["tags"][50] = "Inbox"  # created by the owner in the Paperless UI
    taxonomy = Taxonomy(server.client())
    assert taxonomy.tag("inbox") == 50

    taxonomy.tag("warm-cache")  # populate the cache
    server.named["tags"][77] = "person:Sam"  # another process created it after our cache load
    assert taxonomy.person_tag("Sam") == 77


def test_doc_type_round_trip_and_custom_fields() -> None:
    server = FakePaperless()
    taxonomy = Taxonomy(server.client())
    type_id = taxonomy.document_type("drivers_license")
    assert server.named["document_types"][type_id] == "Driver's License"
    assert taxonomy.doc_type_slug(type_id) == "drivers_license"
    assert taxonomy.doc_type_slug(None) is None

    field_id = taxonomy.custom_field("expires_on")
    assert server.custom_fields[field_id]["data_type"] == "date"
    assert taxonomy.custom_field("expires_on") == field_id


def test_unknown_labels_fall_back_to_other() -> None:
    assert vocab.doc_type_for("Something Odd").slug == "other"
    assert vocab.doc_type_for("passport").label == "Passport"
    assert vocab.doc_type_for("Bill / Invoice").slug == "invoice"
