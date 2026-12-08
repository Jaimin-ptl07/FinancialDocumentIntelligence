from fdi.modules.documents.domain.semantic import SectionType
from fdi.modules.documents.ports.semantic import FakeSemanticClient, SemanticClient
from fdi.shared.llm.call import Operation, Prompt

META = Prompt("test", 1, "a test prompt").meta(Operation.ASK_TURN)


def test_fake_records_and_returns_mapped_label() -> None:
    fake = FakeSemanticClient({"Balance Sheet": SectionType.BALANCE_SHEET.value})
    client: SemanticClient = fake
    result = client.classify("Balance Sheet", "Assets 100", meta=META, system="s")
    assert result.label == "BALANCE_SHEET"
    assert result.usage is None
    assert fake.calls == 1
    assert fake.seen == [("Balance Sheet", "Assets 100")]


def test_fake_defaults_to_other_for_unmapped_heading() -> None:
    fake = FakeSemanticClient({})
    assert fake.classify("Random Heading", "text", meta=META, system="s").label == "OTHER"
