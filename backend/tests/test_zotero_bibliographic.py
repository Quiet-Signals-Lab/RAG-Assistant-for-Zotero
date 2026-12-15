"""Citation hydration and known-item lookups against a small Zotero-shaped database."""

import sqlite3
from unittest.mock import patch

import pytest

from backend.zotero_dbase import ZoteroLibrary

SCHEMA = """
CREATE TABLE items (itemID INTEGER PRIMARY KEY, itemTypeID INT, libraryID INT, key TEXT);
CREATE TABLE itemTypes (itemTypeID INTEGER PRIMARY KEY, typeName TEXT);
CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT);
CREATE TABLE itemData (itemID INT, fieldID INT, valueID INT);
CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value);
CREATE TABLE creators (creatorID INTEGER PRIMARY KEY, firstName TEXT, lastName TEXT, fieldMode INT);
CREATE TABLE creatorTypes (creatorTypeID INTEGER PRIMARY KEY, creatorType TEXT);
CREATE TABLE itemCreators (itemID INT, creatorID INT, creatorTypeID INT, orderIndex INT);
CREATE TABLE groups (groupID INTEGER PRIMARY KEY, libraryID INT, name TEXT);
CREATE TABLE deletedItems (itemID INTEGER PRIMARY KEY);
CREATE TABLE itemAttachments (itemID INTEGER PRIMARY KEY, parentItemID INT, contentType TEXT, path TEXT);
CREATE TABLE tags (tagID INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE itemTags (itemID INT, tagID INT, type INT);
CREATE TABLE collections (collectionID INTEGER PRIMARY KEY, collectionName TEXT);
CREATE TABLE collectionItems (collectionID INT, itemID INT, orderIndex INT);
CREATE TABLE relationPredicates (predicateID INTEGER PRIMARY KEY, predicate TEXT);
CREATE TABLE itemRelations (itemID INT, predicateID INT, object TEXT);
"""


class Library:
    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)
        self.conn.execute("INSERT INTO creatorTypes VALUES (1, 'author'), (2, 'editor')")
        self.conn.execute("INSERT INTO groups VALUES (555, 2, 'Lab group')")

    def _id(self, table, id_col, name_col, name):
        row = self.conn.execute(f"SELECT {id_col} FROM {table} WHERE {name_col} = ?", (name,)).fetchone()
        if row:
            return row[0]
        return self.conn.execute(f"INSERT INTO {table} ({name_col}) VALUES (?)", (name,)).lastrowid

    def add(self, item_id, type_name, key, fields=None, creators=(), library=1):
        type_id = self._id("itemTypes", "itemTypeID", "typeName", type_name)
        self.conn.execute("INSERT INTO items VALUES (?, ?, ?, ?)", (item_id, type_id, library, key))
        for name, value in (fields or {}).items():
            field_id = self._id("fields", "fieldID", "fieldName", name)
            value_id = self.conn.execute("INSERT INTO itemDataValues (value) VALUES (?)", (value,)).lastrowid
            self.conn.execute("INSERT INTO itemData VALUES (?, ?, ?)", (item_id, field_id, value_id))
        for order, (first, last, role) in enumerate(creators):
            creator_id = self.conn.execute(
                "INSERT INTO creators (firstName, lastName, fieldMode) VALUES (?, ?, 0)", (first, last)).lastrowid
            self.conn.execute("INSERT INTO itemCreators VALUES (?, ?, ?, ?)",
                              (item_id, creator_id, 1 if role == "author" else 2, order))
        self.conn.commit()


@pytest.fixture
def zlib(tmp_path):
    path = tmp_path / "zotero.sqlite"
    lib = Library(path)
    lib.add(1, "book", "QX7PL2M4", {
        "title": "The gig economy: A critical introduction", "date": "2020-00-00 2020",
        "publisher": "Polity", "place": "Cambridge", "ISBN": "978-1-5095-3636-8",
    }, [("Jamie", "Woodcock", "author"), ("Mark", "Graham", "author")])
    lib.add(2, "journalArticle", "RIDERS01", {
        "title": "Riders on the storm", "date": "2020-02-00 February 2020",
        "publicationTitle": "Work, Employment and Society", "volume": "34", "issue": "1",
        "pages": "35-54", "DOI": "10.1177/0950017019862954",
    }, [("Arianna", "Tassinari", "author"), ("Vincenzo", "Maccarrone", "author")])
    lib.add(3, "bookSection", "SECTION1", {"title": "Trade union responses", "bookTitle": "A modern guide",
                                           "date": "2021"}, [("Jane", "Editor", "editor")])
    lib.add(4, "attachment", "ATTACH01", {"title": "The gig economy full text PDF"})
    lib.conn.execute("INSERT INTO itemAttachments VALUES (4, 1, 'application/pdf', 'storage:gig.pdf')")
    lib.add(7, "attachment", "SNAPSHOT", {"title": "Snapshot"})
    lib.conn.execute("INSERT INTO itemAttachments VALUES (7, 2, 'text/html', 'storage:page.html')")
    lib.add(5, "book", "GONE0001", {"title": "The gig economy deleted copy", "date": "2020"})
    lib.conn.execute("INSERT INTO deletedItems VALUES (5)")
    lib.add(6, "journalArticle", "GROUP001", {"title": "Group paper 100% real", "date": "2019"},
            [("Ann", "Woodcock", "author")], library=2)
    lib.add(8, "report", "NOAUTHOR", {"title": "Anonymous report", "date": "2018"})
    lib.add(9, "attachment", "ATTACH08", {"title": "Report PDF"})
    lib.conn.execute("INSERT INTO itemAttachments VALUES (9, 8, 'application/pdf', 'storage:report.pdf')")
    lib.conn.commit()
    return ZoteroLibrary(str(path))


def test_common_tags_are_those_on_a_share_of_the_pdf_items(zlib):
    conn = sqlite3.connect(zlib.db_path)
    conn.execute("INSERT INTO tags VALUES (1, 'to read'), (2, 'Riders')")
    conn.execute("INSERT INTO itemTags VALUES (1, 1, 0), (8, 1, 0), (1, 2, 0)")
    conn.commit()
    assert zlib.get_common_tags(share=0.5, min_items=2) == {"to read"}
    assert zlib.get_common_tags() == set()  # fewer than ten items carry any tag


def test_items_with_pdfs_include_those_without_a_creator(zlib):
    items = {it["item_id"]: it for it in zlib.search_parent_items_with_pdfs()}
    assert set(items) == {"1", "8"}
    assert items["1"]["authors"] == "Woodcock,Graham" and items["8"]["authors"] is None
    assert items["8"]["pdf_path"].endswith("/NOAUTHOR/report.pdf") is False  # path is under the attachment's key
    assert items["8"]["pdf_path"].endswith("/ATTACH08/report.pdf")


def test_bibliographic_flattens_fields_and_keeps_creator_order(zlib):
    bib = zlib.get_bibliographic(["1", "2", "3", "999", "not-an-id"])
    assert set(bib) == {"1", "2", "3"}
    book = bib["1"]
    assert book["item_key"] == "QX7PL2M4" and book["item_type"] == "book"
    assert book["year"] == 2020 and book["date"] == "2020"
    assert book["publisher"] == "Polity" and book["place"] == "Cambridge"
    assert [c["last"] for c in book["creators"]] == ["Woodcock", "Graham"]
    assert book["group_id"] is None
    assert book["pdf_key"] == "ATTACH01"
    assert bib["2"]["pdf_key"] is None  # an HTML snapshot is not a PDF
    article = bib["2"]
    assert article["container"] == "Work, Employment and Society"
    assert (article["volume"], article["issue"], article["pages"]) == ("34", "1", "35-54")
    assert article["date"] == "February 2020" and article["doi"] == "10.1177/0950017019862954"
    section = bib["3"]
    assert section["container"] == "A modern guide" and section["creators"][0]["role"] == "editor"


def test_bibliographic_reports_the_group_of_group_items(zlib):
    assert zlib.get_bibliographic([6])["6"]["group_id"] == 555


def test_bibliographic_with_no_ids_does_not_query(zlib):
    assert zlib.get_bibliographic([]) == {}


def test_field_search_skips_attachments_and_deleted_items(zlib):
    found = {item_id for item_id, _ in zlib.find_items_by_field(("title",), "gig economy")}
    assert found == {"1"}


def test_field_search_normalises_isbns(zlib):
    assert zlib.find_items_by_field(("ISBN",), "9781509536368", normalise=True) == [("1", "978-1-5095-3636-8")]
    assert zlib.find_items_by_field(("ISBN",), "9781509536368") == []


def test_field_search_treats_wildcards_literally(zlib):
    assert zlib.find_items_by_field(("title",), "100% real")[0][0] == "6"
    # Only the title that really contains "%", not every title.
    assert [i for i, _ in zlib.find_items_by_field(("title",), "%")] == ["6"]
    assert zlib.find_items_by_field(("title",), "Group_paper") == []


def test_creator_year_search_is_a_case_insensitive_prefix(zlib):
    assert set(zlib.find_items_by_creator_year("woodc", 2020)) == {"1"}
    assert set(zlib.find_items_by_creator_year("Woodcock", 2019)) == {"6"}
    assert zlib.find_items_by_creator_year("Woodcock", 1999) == []


@pytest.fixture
def bot(zlib):
    from backend.interface import ZoteroChatbot
    with patch("backend.interface.ChromaClient"), patch("backend.interface.GraphStore"), patch("backend.interface.ConversationStore"):
        bot = ZoteroChatbot(db_path=zlib.db_path, chroma_path="/nowhere")
    bot.zlib = zlib
    bot.chroma.item_exists.side_effect = lambda item_id: item_id == "1"
    return bot


@pytest.mark.parametrize("query, expected", [
    ("Woodcock 2020", ["1"]),
    ("woodcock & graham (2020)", ["1"]),
    ("Woodcock & Tassinari 2020", []),
    ("10.1177/0950017019862954", ["2"]),
    ("isbn 978-1-5095-3636-8", ["1"]),
    ("the gig economy a critical introduction", ["1"]),
    ('"Riders on the storm"', ["2"]),
    ("how do platform workers organise collectively", []),
])
def test_known_items(bot, query, expected):
    found = bot._known_items(query)
    assert [k["item_id"] for k in found] == expected
    for k in found:
        assert k["indexed"] == (k["item_id"] == "1")


def test_doi_and_title_index_covers_parent_items_only(zlib):
    dois, titles = zlib.get_doi_and_title_index()
    assert dois == {"10.1177/0950017019862954": "2"}
    assert titles["Riders on the storm"] == "2" and titles["Group paper 100% real"] == "6"
    assert "The gig economy full text PDF" not in titles and "The gig economy deleted copy" not in titles


def test_items_with_pdfs_go_by_content_type_and_skip_the_trash(zlib):
    conn = sqlite3.connect(zlib.db_path)
    lib = Library.__new__(Library)
    lib.conn = conn
    lib.add(10, "report", "NOSUFFIX", {"title": "PDF stored without a suffix", "date": "2020"})
    lib.add(11, "attachment", "ATTACH11", {"title": "PDF"})
    conn.execute("INSERT INTO itemAttachments VALUES (11, 10, 'application/pdf', 'storage:download')")
    lib.add(12, "report", "TRASHED1", {"title": "Trashed parent", "date": "2020"})
    lib.add(13, "attachment", "ATTACH13", {"title": "PDF"})
    conn.execute("INSERT INTO itemAttachments VALUES (13, 12, 'application/pdf', 'storage:bin.pdf')")
    conn.execute("INSERT INTO deletedItems VALUES (12)")
    lib.add(14, "report", "TRASHPDF", {"title": "Only its PDF is in the trash", "date": "2020"})
    lib.add(15, "attachment", "ATTACH15", {"title": "PDF"})
    conn.execute("INSERT INTO itemAttachments VALUES (15, 14, 'application/pdf', 'storage:gone.pdf')")
    conn.execute("INSERT INTO deletedItems VALUES (15)")
    lib.add(16, "report", "WEBLINK1", {"title": "A linked URL has no file", "date": "2020"})
    lib.add(17, "attachment", "ATTACH17", {"title": "PDF"})
    conn.execute("INSERT INTO itemAttachments VALUES (17, 16, 'application/pdf', NULL)")
    conn.commit()
    assert {it["item_id"] for it in zlib.search_parent_items_with_pdfs()} == {"1", "8", "10"}


@pytest.mark.parametrize("folder", ["Research #2", "what%20now"])
def test_a_library_path_with_uri_characters_still_opens_read_only(tmp_path, folder):
    path = tmp_path / folder / "zotero.sqlite"
    path.parent.mkdir()
    Library(path).conn.commit()
    lib = ZoteroLibrary(str(path))
    with lib._cursor() as cur:
        cur.execute("SELECT count(*) FROM items")
        with pytest.raises(sqlite3.OperationalError):
            cur.execute("INSERT INTO groups VALUES (1, 1, 'no')")


def test_the_data_folder_is_as_good_as_the_database_file(tmp_path):
    (tmp_path / "zotero.sqlite").touch()
    assert ZoteroLibrary(str(tmp_path)).db_path == str(tmp_path / "zotero.sqlite")



def test_items_with_pdfs_report_their_group_and_none_for_my_library(zlib):
    conn = sqlite3.connect(zlib.db_path)
    conn.execute("INSERT INTO items VALUES (10, (SELECT itemTypeID FROM itemTypes WHERE typeName = 'attachment'), 2, 'ATTACH10')")
    conn.execute("INSERT INTO itemAttachments VALUES (10, 6, 'application/pdf', 'storage:group.pdf')")
    conn.commit()
    items = {it["item_id"]: it for it in zlib.search_parent_items_with_pdfs()}
    assert items["6"]["group_id"] == 555 and items["1"]["group_id"] is None


def test_related_items_are_read_both_ways_and_other_relations_ignored(tmp_path):
    path = tmp_path / "related.sqlite"
    lib = Library(path)
    lib.add(1, "book", "AAAA1111", {"title": "One"})
    lib.add(2, "book", "BBBB2222", {"title": "Two"})
    lib.add(3, "book", "CCCC3333", {"title": "Three"})
    lib.conn.execute("INSERT INTO relationPredicates VALUES (1, 'dc:relation'), (2, 'dc:replaces')")
    lib.conn.execute("INSERT INTO itemRelations VALUES (1, 1, 'http://zotero.org/users/123/items/BBBB2222')")
    lib.conn.execute("INSERT INTO itemRelations VALUES (3, 2, 'http://zotero.org/users/123/items/AAAA1111')")
    lib.conn.commit()
    assert ZoteroLibrary(str(path)).get_related_items() == {"1": ["2"], "2": ["1"]}


def test_a_related_key_is_looked_up_in_the_library_its_uri_names(tmp_path):
    path = tmp_path / "related.sqlite"
    lib = Library(path)
    lib.add(1, "book", "AAAA1111", {"title": "Mine"})
    lib.add(2, "book", "SAMEKEY1", {"title": "Mine too"})
    lib.add(3, "book", "SAMEKEY1", {"title": "Group copy"}, library=2)
    lib.add(4, "book", "DELETED1", {"title": "Gone"})
    lib.conn.execute("INSERT INTO deletedItems VALUES (4)")
    lib.conn.execute("INSERT INTO relationPredicates VALUES (1, 'dc:relation')")
    lib.conn.execute("INSERT INTO itemRelations VALUES (1, 1, 'http://zotero.org/users/123/items/SAMEKEY1')")
    lib.conn.execute("INSERT INTO itemRelations VALUES (2, 1, 'http://zotero.org/groups/555/items/SAMEKEY1')")
    lib.conn.execute("INSERT INTO itemRelations VALUES (1, 1, 'http://zotero.org/users/123/items/DELETED1')")
    lib.conn.commit()
    assert ZoteroLibrary(str(path)).get_related_items() == {"1": ["2"], "2": ["1", "3"], "3": ["2"]}


def test_related_items_are_empty_without_the_relation_tables(tmp_path):
    path = tmp_path / "old.sqlite"
    lib = Library(path)
    lib.conn.executescript("DROP TABLE itemRelations; DROP TABLE relationPredicates;")
    assert ZoteroLibrary(str(path)).get_related_items() == {}
