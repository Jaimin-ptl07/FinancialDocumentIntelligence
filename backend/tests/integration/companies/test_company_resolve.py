"""Resolving a Company name or alias to a Company and its Reports (S2.4).

`CompanyRegistry.resolve_company` is the call agents (S4-S8) scope a question
with, so it must never depend on a `doc_key`. Reports go through the real
stage chain and `resolve_report`; aliases are added the way an Invitee adds
them. Assertions are on what the registry answers."""

import random
import string
import uuid

import pytest

from fdi.core.security import hash_password
from fdi.modules.companies import CompanyRegistry
from fdi.modules.identity.repository import UserRepository
from tests.integration.conftest import fresh_cin, ingest

pytestmark = pytest.mark.integration


def unique_name() -> str:
    """A registered name no other test uses -- the database is shared across
    the session, and every Acme fixture is "Acme Widgets Limited". No letter
    repeats, so `misspelt` always changes it."""
    word = "".join(random.sample(string.ascii_lowercase, k=10)).capitalize()
    return f"{word} Industries Limited"


def annual_report(name: str, cin: str, year_end: int) -> list[str]:
    return [
        f"{name} Annual Report for the year ended 31st March {year_end}.",
        f"{name} CIN: {cin} Registered Office: Mumbai",
    ]


@pytest.fixture
async def invitee_id(session_factory) -> str:
    async with session_factory() as s:
        user = await UserRepository(s).create(
            email=f"invitee-{uuid.uuid4().hex}@example.test",
            password_hash=hash_password("correct-horse-battery-staple"),
        )
        await s.commit()
    return user.id


async def file_report(session_factory, store, *, lines: list[str]) -> tuple[str, str]:
    doc_id = await ingest(session_factory, store, doc_key=f"r-{uuid.uuid4()}", lines=lines)
    async with session_factory() as s:
        link = await CompanyRegistry(s, store).resolve_report(doc_id)
        await s.commit()
    assert link.company_id is not None, link.reason
    return doc_id, link.company_id


async def test_an_alias_resolves_to_the_company_and_its_reports_newest_fiscal_year_first(
    session_factory, store, invitee_id
) -> None:
    name, cin = unique_name(), fresh_cin()
    alias = f"{name.split()[0][:4].upper()}{uuid.uuid4().hex[:4].upper()}"
    # The newer Fiscal year is uploaded first, so upload order alone can't pass.
    fy2526, company_id = await file_report(
        session_factory, store, lines=annual_report(name, cin, 2026)
    )
    fy2425, _ = await file_report(session_factory, store, lines=annual_report(name, cin, 2025))
    async with session_factory() as s:
        await CompanyRegistry(s, store).add_identifier(
            company_id, kind="alias", value=alias, invitee_id=invitee_id
        )
        await s.commit()

    async with session_factory() as s:
        registry = CompanyRegistry(s, store)
        by_alias = await registry.resolve_company(alias.lower())
        by_name = await registry.resolve_company(name.replace("Limited", "Ltd."))
        listed = await registry.company_reports(company_id)

    for resolution in (by_alias, by_name):
        assert resolution.company is not None
        assert (resolution.company.id, resolution.company.cin) == (company_id, cin)
        assert [(r.doc_id, r.fiscal_year) for r in resolution.reports] == [
            (fy2526, "FY2025-26"),
            (fy2425, "FY2024-25"),
        ]
        assert resolution.reports == listed


async def test_a_name_two_companies_share_resolves_to_neither_and_lists_both(
    session_factory, store, invitee_id
) -> None:
    name = unique_name()
    async with session_factory() as s:
        registry = CompanyRegistry(s, store)
        a = await registry.create_company(name=name, cin=fresh_cin(), invitee_id=invitee_id)
        b = await registry.create_company(name=name, cin=fresh_cin(), invitee_id=invitee_id)
        await s.commit()

    async with session_factory() as s:
        resolution = await CompanyRegistry(s, store).resolve_company(name)

    assert resolution.company is None
    assert resolution.reports == []
    assert {c.id for c in resolution.candidates} == {a.id, b.id}


async def test_a_partial_name_is_a_search_not_a_resolution(
    session_factory, store, invitee_id
) -> None:
    name = unique_name()
    async with session_factory() as s:
        registry = CompanyRegistry(s, store)
        company = await registry.create_company(name=name, cin=fresh_cin(), invitee_id=invitee_id)
        await s.commit()

    async with session_factory() as s:
        registry = CompanyRegistry(s, store)
        partial = await registry.resolve_company(name.split()[0])
        unknown = await registry.resolve_company("Zebra Unicorn Holdings")

    assert partial.company is None
    assert [c.id for c in partial.candidates] == [company.id]
    assert (unknown.company, unknown.candidates) == (None, [])


def initialled_name(initials: str) -> str:
    """A registered name whose words start with `initials`, then "Limited":
    random words, so no other test's Company shares the initials."""
    words = [c + "".join(random.choices(string.ascii_lowercase, k=7)) for c in initials.lower()]
    return " ".join(w.capitalize() for w in words) + " Limited"


def random_initials() -> str:
    return "".join(random.choices(string.ascii_uppercase, k=5))


async def test_an_abbreviation_finds_the_company_whose_initials_it_is(
    session_factory, store
) -> None:
    """"TCS" is how a question names Tata Consultancy Services. No alias says
    so, yet the supervisor's scope must still find it: it resolves names
    through `resolve_company` and takes a lone candidate (UX3 Research)."""
    initials = random_initials()
    name, cin = initialled_name(initials), fresh_cin()
    _, company_id = await file_report(session_factory, store, lines=annual_report(name, cin, 2026))

    async with session_factory() as s:
        registry = CompanyRegistry(s, store)
        resolution = await registry.resolve_company(initials)
        with_form = await registry.resolve_company(initials + "L")  # "RIL"-style, legal form kept
        searched = await registry.search(initials.lower())

    assert resolution.company is None  # an abbreviation is a search, not an exact name
    assert [c.id for c in resolution.candidates] == [company_id]
    assert [c.id for c in with_form.candidates] == [company_id]
    assert [c.id for c in searched] == [company_id]


async def test_companies_sharing_initials_are_all_candidates_never_a_guess(
    session_factory, store
) -> None:
    initials = random_initials()
    first, second = initialled_name(initials), initialled_name(initials)
    _, a = await file_report(session_factory, store,
                             lines=annual_report(first, fresh_cin(), 2026))
    _, b = await file_report(session_factory, store,
                             lines=annual_report(second, fresh_cin(), 2026))

    async with session_factory() as s:
        resolution = await CompanyRegistry(s, store).resolve_company(initials)

    assert resolution.company is None
    assert {c.id for c in resolution.candidates} == {a, b}


async def test_a_whole_word_match_ranks_before_an_abbreviation(session_factory, store) -> None:
    word = "".join(random.choices(string.ascii_uppercase, k=4))
    by_initials, cin1 = initialled_name(word), fresh_cin()
    by_word, cin2 = f"{word.capitalize()} Holdings Limited", fresh_cin()
    _, initials_id = await file_report(session_factory, store,
                                       lines=annual_report(by_initials, cin1, 2026))
    _, word_id = await file_report(session_factory, store,
                                   lines=annual_report(by_word, cin2, 2026))

    async with session_factory() as s:
        searched = await CompanyRegistry(s, store).search(word)

    assert [c.id for c in searched] == [word_id, initials_id]


def misspelt(name: str) -> str:
    """`name` with its first word's third and fourth letters swapped --
    "Reliance" -> "Relaince"."""
    first, rest = name.split(" ", 1)
    return f"{first[:2]}{first[3]}{first[2]}{first[4:]} {rest}"


async def test_a_misspelled_name_is_suggested_never_resolved(session_factory, store) -> None:
    """#136: "reliane industries" was refused outright. A near miss is offered
    back as a suggestion -- not a candidate, which a caller may take."""
    name = unique_name()
    _, company_id = await file_report(session_factory, store,
                                      lines=annual_report(name, fresh_cin(), 2026))

    async with session_factory() as s:
        resolution = await CompanyRegistry(s, store).resolve_company(misspelt(name).lower())

    assert resolution.company is None and resolution.candidates == []
    assert [c.id for c in resolution.suggestions] == [company_id]


async def test_every_company_a_misspelling_is_near_is_suggested(
    session_factory, store, invitee_id
) -> None:
    stem = "".join(random.choices(string.ascii_lowercase, k=8)).capitalize()
    async with session_factory() as s:
        registry = CompanyRegistry(s, store)
        a = await registry.create_company(name=f"{stem}a Industries Limited",
                                          cin=fresh_cin(), invitee_id=invitee_id)
        b = await registry.create_company(name=f"{stem}e Industries Limited",
                                          cin=fresh_cin(), invitee_id=invitee_id)
        await s.commit()

    async with session_factory() as s:
        resolution = await CompanyRegistry(s, store).resolve_company(f"{stem}o Industries")

    assert resolution.company is None and resolution.candidates == []
    assert {c.id for c in resolution.suggestions} == {a.id, b.id}


async def test_a_match_leaves_no_room_for_suggestions(session_factory, store, invitee_id) -> None:
    """Fuzzy matching is a fallback: a name that matches by whole words gets
    candidates, and the near misses of it are not mixed in."""
    stem = "".join(random.choices(string.ascii_lowercase, k=8)).capitalize()
    async with session_factory() as s:
        registry = CompanyRegistry(s, store)
        exact = await registry.create_company(name=f"{stem} Holdings Limited",
                                              cin=fresh_cin(), invitee_id=invitee_id)
        await registry.create_company(name=f"{stem}s Holdings Limited",
                                      cin=fresh_cin(), invitee_id=invitee_id)
        await s.commit()

    async with session_factory() as s:
        resolution = await CompanyRegistry(s, store).resolve_company(f"{stem} Holdings")

    assert [c.id for c in resolution.candidates] == [exact.id]
    assert resolution.suggestions == []
