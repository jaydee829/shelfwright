import pytest

from agentic_librarian.agents.services import create_agent_mesh


def test_agent_mesh_delegation_structure():
    """Verify that the Librarian has the correct specialist tools assigned."""
    mesh = create_agent_mesh()
    librarian = mesh["librarian"]

    # Extract tool names from the librarian
    tool_names = [t.name for t in librarian.tools]

    assert "Analyst" in tool_names
    assert "Explorer" in tool_names
    assert "Critic" in tool_names
    # GH #163: the Librarian presents picks and reads the To Read list; it no longer files
    # every recommendation (log_suggestion) or reads unacted suggestions.
    for name in ("present_recommendations", "recall_pitches", "save_to_read", "get_to_read_list"):
        assert name in tool_names
    assert "log_suggestion" not in tool_names
    assert "get_unacted_suggestions" not in tool_names
    assert len(tool_names) == len(set(tool_names))


def test_adk_and_claude_expose_the_same_librarian_tools():
    """Backend parity: every function tool the ADK Librarian holds is one the Claude
    Librarian session is allowed, and the Claude server offers nothing beyond the ADK
    mesh's function tools (the Librarian's plus the specialists')."""
    import pytest

    pytest.importorskip("claude_agent_sdk")
    from agentic_librarian.agents.backends.claude_tools import _TOOL_SCHEMAS

    mesh = create_agent_mesh()
    specialists = {"Analyst", "Explorer", "Critic"}
    adk_librarian = {t.name for t in mesh["librarian"].tools} - specialists
    adk_mesh = adk_librarian | {t.name for role in ("analyst", "critic") for t in mesh[role].tools}
    claude = {short for short, _desc, _schema, _fn in _TOOL_SCHEMAS}
    assert adk_librarian <= claude
    assert claude == adk_mesh


def test_analyst_tool_assignment():
    """Verify the Analyst has its specific data tools."""
    mesh = create_agent_mesh()
    analyst = mesh["analyst"]

    tool_names = [t.name for t in analyst.tools]
    assert "get_user_trope_preferences" in tool_names


def test_critic_tool_assignment():
    """Verify the Critic has its specific evaluation tools."""
    mesh = create_agent_mesh()
    critic = mesh["critic"]

    tool_names = [t.name for t in critic.tools]
    assert "search_internal_database" in tool_names
    assert "check_reading_history" in tool_names


def test_librarian_has_the_enrich_tool():
    mesh = create_agent_mesh()
    tool_names = [t.name for t in mesh["librarian"].tools]
    assert "enrich_and_persist_work" in tool_names


def test_librarian_instruction_is_internal_first_and_series_aware():
    mesh = create_agent_mesh()
    text = mesh["librarian"].instruction
    assert "ONLY when" in text
    assert "enrich_and_persist_work" in text
    assert "SERIES" in text


def test_adk_librarian_carries_trust_boundary_and_confirm():
    mesh = create_agent_mesh()
    text = mesh["librarian"].instruction
    assert "TRUST BOUNDARY" in text
    assert "CONFIRM HISTORY WRITES" in text


def test_adk_librarian_has_the_import_tool_and_flow():
    mesh = create_agent_mesh()
    assert "add_book_to_history" in [t.name for t in mesh["librarian"].tools]
    text = mesh["librarian"].instruction
    assert "add_book_to_history" in text
    confirm = text[text.index("CONFIRM HISTORY WRITES") :]
    assert "add_book_to_history" in confirm


def test_librarian_can_check_reading_history():
    # D1a: the ADK Librarian orchestrator must be able to check history before importing —
    # without this tool its "add only if not already in history" instruction is unfollowable,
    # which is how it logged a duplicate read of an already-owned book.
    mesh = create_agent_mesh()
    assert "check_reading_history" in [t.name for t in mesh["librarian"].tools]


def test_adk_librarian_checks_history_before_import():
    mesh = create_agent_mesh()
    text = mesh["librarian"].instruction
    import_clause = text[text.index("IMPORT:") :]
    assert "check_reading_history" in import_clause


def test_adk_librarian_defaults_to_three_recommendations():
    # A2/#125: count pinned in the orchestrator instruction so Gemini stops returning a single
    # pick; scoped to the WHEN-presenting step, not an unconditional per-message mandate.
    mesh = create_agent_mesh()
    text = mesh["librarian"].instruction
    assert "WHEN you present recommendations" in text
    assert "3 by default" in text


def test_adk_librarian_no_longer_mandates_recs_every_message():
    # #125 anti-regression: the old unconditional "PRESENT 3 recommendations by default" step
    # forced a fresh rec set on every turn, including pure feedback turns.
    mesh = create_agent_mesh()
    text = mesh["librarian"].instruction
    assert "PRESENT 3 recommendations by default" not in text


def test_adk_librarian_has_the_conversational_charter():
    mesh = create_agent_mesh()
    text = mesh["librarian"].instruction
    assert "CONVERSATIONAL CHARTER" in text
    assert "a turn may legitimately contain ZERO recommendations" in " ".join(text.split())
    assert "MULTIPLE ROUNDS" in text


def test_adk_librarian_instruction_is_the_extracted_constant():
    # #125: extracted to a module constant so tests can assert charter parity without
    # constructing an LlmAgent.
    from agentic_librarian.agents.services import ADK_LIBRARIAN_INSTRUCTION

    mesh = create_agent_mesh()
    assert mesh["librarian"].instruction == ADK_LIBRARIAN_INSTRUCTION


def test_critic_has_the_recommendation_candidates_tool():
    mesh = create_agent_mesh()
    assert "get_recommendation_candidates" in [t.name for t in mesh["critic"].tools]


def test_librarian_has_the_recommendation_candidates_tool():
    mesh = create_agent_mesh()
    assert "get_recommendation_candidates" in [t.name for t in mesh["librarian"].tools]


def test_adk_librarian_guarantees_one_new_and_tags_rereads():
    mesh = create_agent_mesh()
    text = mesh["librarian"].instruction
    assert "get_recommendation_candidates" in text
    assert "has_unread" in text
    assert "at least one" in text.lower() and "new" in text.lower()
    assert "[New]" in text and "[Re-read" in text


_AGENT_SETTINGS = ("LIBRARIAN_MODEL", "ANALYST_MODEL", "CRITIC_MODEL", "GEMINI_MODEL")


def _clear_model_settings(monkeypatch) -> None:
    for name in _AGENT_SETTINGS:
        monkeypatch.delenv(name, raising=False)


def test_each_agent_reads_its_own_setting(monkeypatch):
    _clear_model_settings(monkeypatch)
    monkeypatch.setenv("GEMINI_MODEL", "shared-model")
    monkeypatch.setenv("LIBRARIAN_MODEL", "librarian-model")
    monkeypatch.setenv("ANALYST_MODEL", "analyst-model")
    monkeypatch.setenv("CRITIC_MODEL", "critic-model")
    mesh = create_agent_mesh()
    assert mesh["librarian"].model.model == "librarian-model"
    assert mesh["analyst"].model.model == "analyst-model"
    assert mesh["critic"].model.model == "critic-model"


def test_unset_settings_fall_back_to_gemini_model(monkeypatch):
    _clear_model_settings(monkeypatch)
    monkeypatch.setenv("GEMINI_MODEL", "shared-model")
    monkeypatch.setenv("CRITIC_MODEL", "critic-model")
    mesh = create_agent_mesh()
    assert mesh["critic"].model.model == "critic-model"
    assert mesh["librarian"].model.model == "shared-model"
    assert mesh["analyst"].model.model == "shared-model"


def test_all_unset_is_todays_default(monkeypatch):
    _clear_model_settings(monkeypatch)
    mesh = create_agent_mesh()
    for role in ("librarian", "analyst", "critic"):
        assert mesh[role].model.model == "gemini-3.1-flash-lite", role


def test_blank_setting_is_treated_as_unset(monkeypatch):
    _clear_model_settings(monkeypatch)
    monkeypatch.setenv("GEMINI_MODEL", "shared-model")
    for name in ("LIBRARIAN_MODEL", "ANALYST_MODEL", "CRITIC_MODEL"):
        monkeypatch.setenv(name, "")
    mesh = create_agent_mesh()
    for role in ("librarian", "analyst", "critic"):
        assert mesh[role].model.model == "shared-model", role
    monkeypatch.setenv("GEMINI_MODEL", "")
    assert create_agent_mesh()["critic"].model.model == "gemini-3.1-flash-lite"


def test_the_explorer_ignores_the_per_agent_settings(monkeypatch):
    _clear_model_settings(monkeypatch)
    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    monkeypatch.delenv("EXPLORER_MODEL", raising=False)
    for name in ("LIBRARIAN_MODEL", "ANALYST_MODEL", "CRITIC_MODEL"):
        monkeypatch.setenv(name, "other-model")
    assert create_agent_mesh()["explorer"].model.model == "gemini-3.5-flash-lite"


def test_critic_verdict_setting_sets_the_schema(monkeypatch):
    from agentic_librarian.agents import prompts
    from agentic_librarian.agents.schemas import CriticVerdict

    monkeypatch.delenv("CHAT_CRITIC_VERDICT", raising=False)
    off = create_agent_mesh()["critic"]
    assert off.output_schema is None
    assert off.instruction == prompts.CRITIC_INSTRUCTION

    monkeypatch.setenv("CHAT_CRITIC_VERDICT", "on")
    on = create_agent_mesh()["critic"]
    assert on.output_schema is CriticVerdict
    assert on.instruction == prompts.CRITIC_INSTRUCTION + prompts.CRITIC_VERDICT_INSTRUCTION
    assert [t.name for t in on.tools] == [t.name for t in off.tools]


@pytest.mark.parametrize("value", ["", "off", "1", "true"])
def test_only_the_word_on_enables_the_critic_verdict(monkeypatch, value):
    monkeypatch.setenv("CHAT_CRITIC_VERDICT", value)
    assert create_agent_mesh()["critic"].output_schema is None


def test_the_librarian_covers_a_critic_with_a_schema_by_the_same_callback_as_the_analyst(monkeypatch):
    """ADR-099: the Librarian's callback reads each AgentTool's output_schema, so the Critic is
    covered exactly when the setting gives it one (the driven turn is in
    test_specialist_schema_failure.py)."""
    from google.adk.tools import AgentTool

    from agentic_librarian.agents.schemas import CriticVerdict
    from agentic_librarian.agents.services import _specialist_schema_failure

    monkeypatch.setenv("CHAT_CRITIC_VERDICT", "on")
    librarian = create_agent_mesh()["librarian"]
    assert librarian.on_tool_error_callback is _specialist_schema_failure
    agents = {t.name: t.agent for t in librarian.tools if isinstance(t, AgentTool)}
    assert agents["Analyst"].output_schema is not None
    assert agents["Critic"].output_schema is CriticVerdict


def test_explorer_list_setting_sets_json_schema_and_keeps_search(monkeypatch):
    from google.adk.tools.google_search_tool import GoogleSearchTool

    from agentic_librarian.agents.schemas import Discoveries

    monkeypatch.delenv("CHAT_EXPLORER_LIST", raising=False)
    off = create_agent_mesh()["explorer"]
    assert off.generate_content_config is None
    assert off.output_schema is None

    monkeypatch.setenv("CHAT_EXPLORER_LIST", "on")
    on = create_agent_mesh()["explorer"]
    config = on.generate_content_config
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == Discoveries.model_json_schema()
    assert config.response_schema is None
    # The schema rides in the request config, never as output_schema: ADK enforces that through
    # function calling, which cannot share a request with the built-in search.
    assert on.output_schema is None
    assert [type(t) for t in on.tools] == [GoogleSearchTool]
    assert on.instruction == off.instruction
    assert on.model.model == off.model.model
    assert on.output_key == off.output_key == "discoveries"
    assert on.after_model_callback == off.after_model_callback


@pytest.mark.parametrize("value", ["", "off", "1", "true"])
def test_only_the_word_on_enables_the_explorer_list(monkeypatch, value):
    monkeypatch.setenv("CHAT_EXPLORER_LIST", value)
    assert create_agent_mesh()["explorer"].generate_content_config is None
