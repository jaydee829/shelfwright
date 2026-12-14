"""GH #193: Gemini reads GEMINI_API_KEY (falling back to the pre-split GOOGLE_SEARCH_API_KEY);
Custom Search reads GOOGLE_SEARCH_API_KEY only. Every Gemini client is checked, because one
missed call site keeps sending the Custom Search key to Gemini, which a restricted key refuses."""

import os
import re
from pathlib import Path

import pytest
from google import genai

from agentic_librarian.core import api_keys

REPO = Path(__file__).resolve().parents[2]
GEMINI = "gemini-only-key"
SEARCH = "custom-search-key"


@pytest.fixture
def keys(monkeypatch):
    """Sets (GEMINI_API_KEY, GOOGLE_SEARCH_API_KEY); None removes one. A local .env may have
    put either in the environment, so both are always set or removed explicitly."""

    def set_keys(gemini: str | None, search: str | None) -> None:
        for name, value in (("GEMINI_API_KEY", gemini), ("GOOGLE_SEARCH_API_KEY", search)):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)

    return set_keys


@pytest.fixture
def built_clients(monkeypatch):
    """Records the api_key of every genai.Client built (no network)."""
    built: list[str | None] = []

    class FakeClient:
        def __init__(self, api_key=None, **_kwargs):
            built.append(api_key)

    monkeypatch.setattr(genai, "Client", FakeClient)
    return built


@pytest.mark.parametrize(
    ("gemini", "search", "expected"),
    [
        (GEMINI, SEARCH, GEMINI),
        (GEMINI, None, GEMINI),
        (None, SEARCH, SEARCH),
        ("", SEARCH, SEARCH),
        (None, None, None),
    ],
)
def test_gemini_key_order(keys, gemini, search, expected):
    keys(gemini, search)
    assert api_keys.gemini_api_key() == expected


@pytest.mark.parametrize(("gemini", "search", "expected"), [(GEMINI, SEARCH, SEARCH), (GEMINI, None, None)])
def test_the_custom_search_key_never_falls_back_to_the_gemini_key(keys, gemini, search, expected):
    keys(gemini, search)
    assert api_keys.custom_search_api_key() == expected


def _grounded_llm():
    from agentic_librarian.scouts.grounded_llm import GeminiGroundedLLM

    return GeminiGroundedLLM()


def _web_search():
    from agentic_librarian.scouts.web_identify import GeminiWebSearch

    return GeminiWebSearch()


def _llm_scout():
    from agentic_librarian.scouts.metadata_scout import DirectKnowledgeScout

    return DirectKnowledgeScout()


def _style_scout():
    from agentic_librarian.style_vocab.scout import EvidenceStyleScout

    return EvidenceStyleScout.from_settings()


def _discriminator():
    from agentic_librarian.style_vocab.discriminator import Discriminator

    return Discriminator.from_settings()


@pytest.mark.parametrize("build", [_grounded_llm, _web_search, _llm_scout, _style_scout, _discriminator])
@pytest.mark.parametrize(("gemini", "expected"), [(GEMINI, GEMINI), (None, SEARCH)])
def test_every_gemini_client_uses_the_gemini_key(monkeypatch, keys, built_clients, build, gemini, expected):
    monkeypatch.setenv("AGENT_BACKEND", "adk")
    keys(gemini, SEARCH)

    build()

    assert built_clients and set(built_clients) == {expected}


def test_the_shared_embedding_client_uses_the_gemini_key(monkeypatch, keys, built_clients):
    from agentic_librarian.scouts import utils

    monkeypatch.setattr(utils, "_shared_client", None)
    keys(GEMINI, SEARCH)

    utils.get_shared_genai_client()

    assert built_clients == [GEMINI]


@pytest.mark.parametrize("build", [_llm_scout, _style_scout, _discriminator, _grounded_llm])
def test_the_gemini_key_alone_is_enough(monkeypatch, keys, built_clients, build):
    monkeypatch.setenv("AGENT_BACKEND", "adk")
    keys(GEMINI, None)

    build()

    assert set(built_clients) == {GEMINI}


def test_the_trope_manager_needs_only_the_gemini_key(keys):
    from agentic_librarian.scouts.trope_manager import TropeManager

    keys(GEMINI, None)
    assert TropeManager(session=None)._api_key == GEMINI
    keys(None, None)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        TropeManager(session=None)


@pytest.fixture
def no_google_api_key(monkeypatch):
    """Unset GOOGLE_API_KEY so that teardown restores it: a delenv of an unset variable records
    nothing, and the code under test may write it."""
    monkeypatch.setenv("GOOGLE_API_KEY", "placeholder")
    monkeypatch.delenv("GOOGLE_API_KEY")


def test_adk_credentials_leave_the_gemini_key_to_google_genai(keys, no_google_api_key):
    """google-genai reads GOOGLE_API_KEY, then GEMINI_API_KEY, and warns on every client when
    both are set; copying GEMINI_API_KEY into GOOGLE_API_KEY would add that warning."""
    from google.genai._api_client import get_env_api_key

    from agentic_librarian.agents import runtime

    keys(GEMINI, SEARCH)

    runtime._ensure_adk_credentials()

    assert "GOOGLE_API_KEY" not in os.environ
    assert get_env_api_key() == GEMINI  # what ADK's genai client will use


def test_adk_credentials_fall_back_to_the_pre_split_key_when_no_gemini_key(keys, no_google_api_key):
    from agentic_librarian.agents import runtime

    keys(None, SEARCH)

    runtime._ensure_adk_credentials()

    assert os.environ["GOOGLE_API_KEY"] == SEARCH


def test_adk_credentials_keep_an_explicit_google_api_key(monkeypatch, keys):
    from agentic_librarian.agents import runtime

    monkeypatch.setenv("GOOGLE_API_KEY", "explicit")
    keys(None, SEARCH)

    runtime._ensure_adk_credentials()

    assert os.environ["GOOGLE_API_KEY"] == "explicit"


@pytest.mark.parametrize(("google", "warned"), [("a-different-key", True), (GEMINI, False)])
def test_two_different_adk_keys_warn_once_without_the_values(monkeypatch, keys, caplog, google, warned):
    from agentic_librarian.agents import runtime

    monkeypatch.setattr(runtime, "_warned_key_mismatch", False)
    monkeypatch.setenv("GOOGLE_API_KEY", google)
    keys(GEMINI, SEARCH)
    caplog.set_level("WARNING", logger=runtime.__name__)

    runtime._ensure_adk_credentials()
    runtime._ensure_adk_credentials()

    messages = [r.getMessage() for r in caplog.records if r.name == runtime.__name__]
    assert len(messages) == (1 if warned else 0)
    assert all(GEMINI not in m and google not in m for m in messages)
    assert os.environ["GOOGLE_API_KEY"] == google


class _FakeCse:
    def __init__(self):
        self.list_calls = []

    def cse(self):
        return self

    def list(self, **kwargs):
        self.list_calls.append(kwargs)
        return self

    def execute(self):
        return {"items": [{"link": "https://www.audible.com/pd/x"}]}


def _audible_scout(monkeypatch, built_clients):
    from agentic_librarian.scouts import metadata_scout

    monkeypatch.setenv("AGENT_BACKEND", "adk")
    monkeypatch.setenv("SEARCH_ENGINE_ID", "cx-id")
    builds = []
    service = _FakeCse()

    def fake_build(name, version, **kwargs):
        builds.append((name, version, kwargs["developerKey"]))
        return service

    monkeypatch.setattr(metadata_scout, "build", fake_build)
    return metadata_scout.AudiobookScout(), builds


def test_custom_search_uses_its_own_key_and_never_the_gemini_key(monkeypatch, keys, built_clients):
    keys(GEMINI, SEARCH)
    scout, builds = _audible_scout(monkeypatch, built_clients)

    assert scout.search_audible_link("Piranesi") == "https://www.audible.com/pd/x"

    assert builds == [("customsearch", "v1", SEARCH)]
    assert built_clients == [GEMINI]  # its Gemini extraction client still gets the Gemini key


def test_custom_search_refuses_without_its_key_even_when_the_gemini_key_is_set(monkeypatch, keys, built_clients):
    keys(GEMINI, None)
    scout, builds = _audible_scout(monkeypatch, built_clients)

    with pytest.raises(ValueError, match="GOOGLE_SEARCH_API_KEY"):
        scout.search_audible_link("Piranesi")

    assert builds == []


# --- deployment wiring: the secret is mounted under the name the code reads --------------------------

SECRET = "librarian-gemini-key"


def test_the_service_mounts_the_gemini_secret_unconditionally():
    import yaml

    workflow = yaml.safe_load((REPO / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8"))
    (deploy,) = [s for s in workflow["jobs"]["deploy"]["steps"] if s.get("id") == "deploy"]
    (secrets_flag,) = [p for p in deploy["with"]["flags"].split("--") if p.startswith("set-secrets=")]
    unconditional = re.sub(r"\$\{\{.*?\}\}", "", secrets_flag)
    assert f"{api_keys.GEMINI_KEY_ENV}={SECRET}:latest" in unconditional.split("=", 1)[1].split(",")
    assert f"{api_keys.CUSTOM_SEARCH_KEY_ENV}=librarian-google-search-key:latest" in unconditional


def test_the_secret_is_named_once_and_created_like_the_others():
    config = (REPO / "infra" / "00-config.sh").read_text(encoding="utf-8")
    assert f'export SECRET_GEMINI="{SECRET}"' in config
    create = (REPO / "infra" / "09-prod-secrets.sh").read_text(encoding="utf-8")
    assert ': "${GEMINI_API_KEY:?export GEMINI_API_KEY before running}"' in create
    assert re.search(r'create_secret "\$\{SECRET_GEMINI\}"\s+"\$\{GEMINI_API_KEY\}"', create)
    # The value is piped, never echoed.
    assert 'echo "${GEMINI_API_KEY}' not in create and "printf '%s' \"${value}\"" in create


@pytest.mark.parametrize(
    "script", ["11-style-rescout-jobs.sh", "12-style-vocabulary-jobs.sh", "13-trope-vocabulary-jobs.sh"]
)
def test_each_grounded_job_mounts_the_gemini_key(script):
    code = (REPO / "infra" / script).read_text(encoding="utf-8")
    mounts = re.findall(r'--set-secrets="([^"]+)"', code)
    grounded = [m for m in mounts if "GOOGLE_SEARCH_API_KEY=" in m]
    assert grounded and all(f"{api_keys.GEMINI_KEY_ENV}=${{SECRET_GEMINI}}:latest" in m for m in grounded)


@pytest.mark.parametrize(
    "path",
    [
        ".env.example",
        ".github/workflows/deploy.yml",
        ".github/workflows/images.yml",
        ".github/workflows/lint.yml",
        "infra/11-style-rescout-jobs.sh",
        "infra/12-style-vocabulary-jobs.sh",
        "infra/13-trope-vocabulary-jobs.sh",
    ],
)
def test_nothing_deployed_sets_a_retired_2_5_model(path):
    text = (REPO / path).read_text(encoding="utf-8")
    assert not re.search(r"(GROUNDING_MODEL|EXPLORER_MODEL|STYLE_\w+_MODEL)=gemini-2\.5", text)
