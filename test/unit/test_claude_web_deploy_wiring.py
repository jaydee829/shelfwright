"""deploy.yml and Claude in the web chat (GH #190 slice 7, S3): opt-in behind the repo Variable CLAUDE_WEB_SECRETS.

What this pins, which no runtime test can see:
* with the Variable unset (or any value but `enabled`), `gcloud run deploy` gets exactly today's flags. `--set-secrets`
  and `--set-env-vars` replace the whole set, so a slip in the new block would drop or add a production setting;
* a `--set-secrets` entry whose secret does not exist, or that the runtime account cannot read, fails the deploy, so the
  two secrets are named only behind the Variable;
* the allow-list and the key never pass through a repo Variable or `--set-env-vars` (the repo and its Actions logs are
  public): only the secrets' names are in the workflow.

The flags are rendered the way GitHub evaluates `${{ }}` (`_render`): an unset Variable is `''`, `&&` and `||` give one
of their operands, `==` ignores case, `format` fills `{0}`, `fromJSON` reads JSON, and `contains` on an array is true
when an element equals the item, ignoring case.

A reader's own Claude key (GH #192 slice 6, ADR-152) is the second switch here, the repo Variable CLAUDE_OWN_KEYS. It
adds two plain settings and no secret: `CLAUDE_OWN_KEYS=enabled` and `KMS_KEY_NAME`, the name of the KMS key
`infra/14-kms.sh` creates. Pinned below: unset or any other value leaves the flags as they are; the two switches
combine in all four ways; switching off removes both settings (`--set-env-vars` replaces the whole set); the key name is
the script's; the two variables that would make Google's KMS client log keys are never set by the deploy.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from test.unit.test_access_deploy_wiring import DEPLOY, _flags

# The deploy step's flags before this slice, as the workflow source has them (folded by YAML into one line).
TODAY = (
    "--allow-unauthenticated --service-account=librarian-api-runtime@${{ vars.GCP_PROJECT_ID }}.iam.gserviceaccount.com"
    " --add-cloudsql-instances=${{ vars.GCP_CLOUDSQL_CONNECTION }}"
    " --set-secrets=DATABASE_URL=librarian-db-url:latest,GEMINI_API_KEY=librarian-gemini-key:latest,"
    "GOOGLE_BOOKS_API_KEY=librarian-google-books-key:latest,HARDCOVER_API_KEY=librarian-hardcover-key:latest"
    "${{ vars.ACCESS_REQUEST_SECRETS == 'enabled' && ',SMTP_PASSWORD=librarian-smtp-password:latest,"
    "ACCESS_REQUEST_SIGNING_SECRET=librarian-access-signing-secret:latest' || '' }}"
    " --set-env-vars=SIGNUP_MODE=invite,GOOGLE_CLOUD_PROJECT=${{ vars.GCP_PROJECT_ID }},AGENT_BACKEND=adk,"
    "GEMINI_MODEL=gemini-3.1-flash-lite,LIBRARIAN_MODEL=gemini-3.5-flash-lite,"
    "CHAT_READER_PROFILE=${{ vars.CHAT_READER_PROFILE || 'off' }},CHAT_SERIES_ORDER=${{ vars.CHAT_SERIES_ORDER || 'off' }},"
    "CHAT_IDEAS=${{ vars.CHAT_IDEAS || 'off' }},CHAT_CYCLE_CRITIC=${{ vars.CHAT_CYCLE_CRITIC || 'off' }},"
    "CLOUD_TASKS_QUEUE=${{ vars.GCP_CLOUD_TASKS_QUEUE }},IMPORT_TASKS_QUEUE=${{ vars.GCP_IMPORT_TASKS_QUEUE }},"
    "ENRICH_TARGET_BASE_URL=${{ vars.GCP_RUN_BASE_URL }},ENRICH_INVOKER_SA=${{ vars.GCP_ENRICH_INVOKER_SA }},"
    "ENRICH_OIDC_AUDIENCE=${{ vars.GCP_RUN_BASE_URL }},APP_BASE_URL=https://shelfwright.app,SMTP_HOST=smtp.resend.com,"
    "SMTP_PORT=465,SMTP_USERNAME=resend,ACCESS_REQUEST_MAIL_FROM=access@shelfwright.app,"
    "ACCESS_REQUEST_NOTIFY_TO=shelfwright.app@gmail.com,STYLE_SCOUT_MODE=${{ vars.STYLE_SCOUT_MODE || 'tags' }},"
    "OPEN_LIBRARY_CONTACT=${{ vars.OPEN_LIBRARY_CONTACT || '' }},WEB_FALLBACK_MODE=${{ vars.WEB_FALLBACK_MODE || 'off' }},"
    "WEB_FALLBACK_DAILY_CAP=${{ vars.WEB_FALLBACK_DAILY_CAP || '25' }}"
    " --max-instances=2 --min-instances=0 --memory=2Gi"
)

SECRETS_BLOCK = (
    "${{ vars.CLAUDE_WEB_SECRETS == 'enabled' && ',CLAUDE_WEB_ALLOWED_USERS=librarian-claude-web-allow:latest,"
    "CLAUDE_CHAT_API_KEY=librarian-claude-chat-key:latest' || '' }}"
)
PRESET_BLOCK = (
    "${{ vars.CLAUDE_WEB_SECRETS == 'enabled'"
    """ && contains(fromJSON('["economy","balanced","best"]'), vars.CLAUDE_WEB_PRESET)"""
    " && format(',CLAUDE_WEB_PRESET={0}', vars.CLAUDE_WEB_PRESET) || '' }}"
)
NEW_SECRETS = [
    "CLAUDE_WEB_ALLOWED_USERS=librarian-claude-web-allow:latest",
    "CLAUDE_CHAT_API_KEY=librarian-claude-chat-key:latest",
]

# A reader's own key (GH #192 slice 6). The service is told the literal word `enabled`, never the Variable's value.
OWN_KEYS_BLOCK = (
    "${{ vars.CLAUDE_OWN_KEYS == 'enabled' && format(',CLAUDE_OWN_KEYS=enabled,"
    "KMS_KEY_NAME=projects/{0}/locations/us-central1/keyRings/librarian/cryptoKeys/reader-keys', vars.GCP_PROJECT_ID)"
    " || '' }}"
)
ROOT = Path(__file__).resolve().parents[2]
# The two variables that make Google's KMS client, or gRPC under it, write a reader's plaintext key to a log (ADR-149).
KMS_LOGGING_VARIABLES = ("GOOGLE_SDK_PYTHON_LOGGING_SCOPE", "GRPC_TRACE")

# Stand-ins for the Variables production has; none is a real value.
BASE_VARS = {
    "GCP_PROJECT_ID": "proj",
    "GCP_CLOUDSQL_CONNECTION": "proj:region:sql",
    "GCP_CLOUD_TASKS_QUEUE": "q-enrich",
    "GCP_IMPORT_TASKS_QUEUE": "q-import",
    "GCP_RUN_BASE_URL": "https://run.example",
    "GCP_ENRICH_INVOKER_SA": "invoker@proj.example",
    "ACCESS_REQUEST_SECRETS": "enabled",
    "CHAT_IDEAS": "on",
}

_TOKEN = re.compile(r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<op>==|&&|\|\||[(),])|(?P<name>[A-Za-z_][\w.\-]*))")


def _tokens(expression: str) -> list[tuple[str, str]]:
    tokens, pos, expression = [], 0, expression.strip()
    while pos < len(expression):
        match = _TOKEN.match(expression, pos)
        assert match and match.end() > pos, f"cannot read {expression[pos:]!r}"
        kind = match.lastgroup
        tokens.append((kind, match.group(kind)))
        pos = match.end()
    return tokens


def _truthy(value: object) -> bool:
    # GitHub's falsy values are false, 0, '' and null; an array or object is truthy, even an empty one.
    return bool(value) if isinstance(value, (bool, int, str)) or value is None else True


def _evaluate(expression: str, variables: dict[str, str]) -> str:
    """One `${{ }}` expression of the kinds the deploy step uses, evaluated as GitHub does."""
    tokens = _tokens(expression)
    pos = 0

    def peek() -> str | None:
        return tokens[pos][1] if pos < len(tokens) else None

    def take(expected: str | None = None) -> tuple[str, str]:
        nonlocal pos
        token = tokens[pos]
        assert expected is None or token[1] == expected, f"expected {expected!r}, got {token[1]!r}"
        pos += 1
        return token

    def atom() -> object:
        kind, text = take()
        if kind == "str":
            return text[1:-1].replace("''", "'")
        if text == "(":
            value = either()
            take(")")
            return value
        if text in ("format", "contains", "fromJSON"):
            take("(")
            args = [either()]
            while peek() == ",":
                take(",")
                args.append(either())
            take(")")
            if text == "fromJSON":
                (value,) = args
                return json.loads(value)
            if text == "contains":
                search, item = args
                if isinstance(search, list):
                    return any(str(element).casefold() == str(item).casefold() for element in search)
                return str(item).casefold() in str(search).casefold()
            template, *values = args
            return re.sub(r"\{(\d+)\}", lambda m: str(values[int(m.group(1))]), template)
        assert kind == "name" and text.startswith("vars."), f"unexpected {text!r} in a deploy flag"
        return variables.get(text.removeprefix("vars."), "")  # an unset Variable is the empty string

    def compare() -> object:
        left = atom()
        if peek() == "==":
            take("==")
            right = atom()
            return str(left).casefold() == str(right).casefold()  # GitHub ignores case when comparing strings
        return left

    def both() -> object:
        value = compare()
        while peek() == "&&":
            take("&&")
            right = compare()
            value = right if _truthy(value) else value
        return value

    def either() -> object:
        value = both()
        while peek() == "||":
            take("||")
            right = both()
            value = value if _truthy(value) else right
        return value

    result = either()
    assert pos == len(tokens), f"unread tokens in {expression!r}"
    assert isinstance(result, str), f"{expression!r} renders a {type(result).__name__}"
    return result


def _render(text: str, variables: dict[str, str]) -> str:
    return re.sub(r"\$\{\{(.*?)\}\}", lambda m: _evaluate(m.group(1), variables), text)


def _rendered_flag(text: str, name: str) -> str:
    (value,) = [part.removeprefix(f"--{name}=") for part in text.split(" ") if part.startswith(f"--{name}=")]
    return value


def _vars(**overrides: str | None) -> dict[str, str]:
    variables = dict(BASE_VARS)
    for name, value in overrides.items():
        if value is None:
            variables.pop(name, None)
        else:
            variables[name] = value
    return variables


def test_the_source_is_todays_with_the_blocks_added_after_the_lists_they_extend():
    flags = _flags()
    assert flags.count(SECRETS_BLOCK) == 1 and flags.count(PRESET_BLOCK) == 1 and flags.count(OWN_KEYS_BLOCK) == 1
    assert flags.replace(SECRETS_BLOCK, "").replace(PRESET_BLOCK, "").replace(OWN_KEYS_BLOCK, "") == TODAY
    # Each sits at the end of its list, with no space before it: rendered empty, it leaves no trace.
    assert f"'' }}}}{SECRETS_BLOCK} --set-env-vars=" in flags
    assert f"|| '25' }}}}{PRESET_BLOCK}{OWN_KEYS_BLOCK} --max-instances=2" in flags


@pytest.mark.parametrize("access", ["enabled", None])
@pytest.mark.parametrize("preset", [None, "", "best", "economy,best"])
@pytest.mark.parametrize("switch", [None, "", "disabled", "on", "true", "enable", "enabled ", " enabled", "'enabled'"])
def test_unset_or_any_other_value_deploys_exactly_todays_flags(switch, preset, access):
    variables = _vars(CLAUDE_WEB_SECRETS=switch, CLAUDE_WEB_PRESET=preset, ACCESS_REQUEST_SECRETS=access)

    assert _render(_flags(), variables) == _render(TODAY, variables)


@pytest.mark.parametrize("switch", ["enabled", "Enabled", "ENABLED"])
@pytest.mark.parametrize("preset", [None, ""])
def test_enabled_mounts_the_two_secrets_and_no_preset_when_its_variable_is_unset(switch, preset):
    # GitHub's `==` ignores case, so `Enabled` turns it on too; nothing else does (the test above).
    variables = _vars(CLAUDE_WEB_SECRETS=switch, CLAUDE_WEB_PRESET=preset)
    rendered, today = _render(_flags(), variables), _render(TODAY, variables)

    assert _rendered_flag(rendered, "set-secrets").split(",") == [
        *_rendered_flag(today, "set-secrets").split(","),
        *NEW_SECRETS,
    ]
    assert _rendered_flag(rendered, "set-env-vars") == _rendered_flag(today, "set-env-vars")
    # Every other flag as today.
    strip = re.compile(r"--set-(secrets|env-vars)=\S*")
    assert strip.sub("", rendered) == strip.sub("", today)


PRESETS = ("economy", "balanced", "best")


@pytest.mark.parametrize(
    "preset",
    [
        *PRESETS,
        "Best",  # contains() ignores case: passed, and the app refuses it by name (a listed account gets Gemini)
        "economy,FOO=bar",
        "economy,CHAT_IDEAS=off",
        "economy --no-allow-unauthenticated",
        "economy best",
        "economy\n",
        " best",
        "FOO=bar",
        "'economy'",
        '"economy"',
        '["economy"]',
        "   ",
        "",
        None,
    ],
)
def test_enabled_passes_the_preset_only_when_it_is_one_of_the_three_names(preset):
    # Anything else renders nothing, so a pasted or mistyped value cannot add a setting or a gcloud flag.
    variables = _vars(CLAUDE_WEB_SECRETS="enabled", CLAUDE_WEB_PRESET=preset)
    today = _render(TODAY, variables)
    secrets, env = _rendered_flag(today, "set-secrets"), _rendered_flag(today, "set-env-vars")
    passed = preset is not None and preset.casefold() in PRESETS
    expected = today.replace(
        f"--set-secrets={secrets} ", f"--set-secrets={secrets},{','.join(NEW_SECRETS)} ", 1
    ).replace(f"--set-env-vars={env} ", f"--set-env-vars={env}{f',CLAUDE_WEB_PRESET={preset}' if passed else ''} ", 1)
    assert expected != today

    assert _render(_flags(), variables) == expected


def test_the_list_and_the_key_are_secrets_named_with_latest_and_never_a_plain_setting():
    flags = _flags()
    for variables in (_vars(), _vars(CLAUDE_WEB_SECRETS="enabled", CLAUDE_WEB_PRESET="best")):
        env = _rendered_flag(_render(flags, variables), "set-env-vars")
        names = [pair.split("=", 1)[0] for pair in env.split(",")]
        assert "CLAUDE_WEB_ALLOWED_USERS" not in names and "CLAUDE_CHAT_API_KEY" not in names
    text = DEPLOY.read_text(encoding="utf-8")
    # Never through a repo Variable or an Actions secret: Secret Manager, mounted by Cloud Run, alone.
    for name in ("CLAUDE_WEB_ALLOWED_USERS", "CLAUDE_CHAT_API_KEY"):
        assert f"vars.{name}" not in text and f"secrets.{name}" not in text


def test_the_new_blocks_hold_no_value_only_names():
    literals = {
        match.group(0) for block in (SECRETS_BLOCK, PRESET_BLOCK) for match in re.finditer(r"'(?:[^']|'')*'", block)
    }
    assert literals == {
        "'enabled'",
        "''",
        "',CLAUDE_WEB_ALLOWED_USERS=librarian-claude-web-allow:latest,CLAUDE_CHAT_API_KEY=librarian-claude-chat-key:latest'",
        "',CLAUDE_WEB_PRESET={0}'",
        """'["economy","balanced","best"]'""",
    }
    assert set(re.findall(r"vars\.\w+", SECRETS_BLOCK + PRESET_BLOCK)) == {
        "vars.CLAUDE_WEB_SECRETS",
        "vars.CLAUDE_WEB_PRESET",
    }


def test_no_other_step_reads_or_prints_a_claude_setting():
    # The deploy action prints its gcloud command; nothing else may touch these names (an echo would be public).
    steps = yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))["jobs"]["deploy"]["steps"]
    for step in steps:
        if step.get("id") == "deploy":
            continue
        assert "CLAUDE_" not in yaml.safe_dump(step), step.get("name")


def test_the_rendered_flags_split_into_whole_pairs():
    # `--set-env-vars` and `--set-secrets` split on commas, the flag list on spaces: a block that left a stray comma
    # or space would hand gcloud a broken pair.
    rendered = _render(_flags(), _vars(CLAUDE_WEB_SECRETS="enabled", CLAUDE_WEB_PRESET="balanced"))
    for name in ("set-secrets", "set-env-vars"):
        pairs = _rendered_flag(rendered, name).split(",")
        assert all(re.fullmatch(r"[A-Z][A-Z0-9_]*=\S*", pair) for pair in pairs), name
        keys = [pair.split("=", 1)[0] for pair in pairs]
        assert len(keys) == len(set(keys)), name


def test_the_runbook_names_the_same_secrets_and_variables():
    runbook = (Path(__file__).resolve().parents[2] / "docs" / "runbooks" / "claude-web-chat-switch-on.md").read_text(
        encoding="utf-8"
    )
    for name in ("librarian-claude-web-allow", "librarian-claude-chat-key", "CLAUDE_WEB_SECRETS", "CLAUDE_WEB_PRESET"):
        assert name in runbook
    # The key goes in by the owner's own hand, from standard input: never as an argument or through a file.
    assert "gcloud secrets create librarian-claude-chat-key --replication-policy=automatic --data-file=-" in runbook


# --- A reader's own Claude key (GH #192 slice 6, ADR-152) ---------------------------------------------------------

OWN_OFF = [
    None,
    "",
    "disabled",
    "off",
    "on",
    "true",
    "1",
    "yes",
    "enable",
    "enabled ",
    " enabled",
    "'enabled'",
    "enabled,",
]
OWN_ON = ["enabled", "Enabled", "ENABLED"]  # GitHub's `==` ignores case; the service is still told `enabled`
WEB = [None, "enabled"]


def _kms_key_name(project: str) -> str:
    """The key name `infra/14-kms.sh` prints, built from the script's own ring, key and region, not from the workflow."""
    script = (ROOT / "infra" / "14-kms.sh").read_text(encoding="utf-8")
    config = (ROOT / "infra" / "00-config.sh").read_text(encoding="utf-8")
    (ring,) = re.findall(r'^KEY_RING="([^"]+)"$', script, re.M)
    (key,) = re.findall(r'^KEY="([^"]+)"$', script, re.M)
    (region,) = re.findall(r'^export REGION="\$\{REGION:-([^}]+)\}"$', config, re.M)
    # What the script tells the owner the deploy will set: the same shape, so the two cannot drift apart unseen.
    printed = "KMS_KEY_NAME=projects/${PROJECT_ID}/locations/${REGION}/keyRings/${KEY_RING}/cryptoKeys/${KEY}"
    assert f'echo "{printed}"' in script
    return f"projects/{project}/locations/{region}/keyRings/{ring}/cryptoKeys/{key}"


def _expected(variables: dict[str, str]) -> str:
    """Today's flags plus what each switch adds, built from TODAY alone (not from the workflow under test)."""
    today = _render(TODAY, variables)
    secrets, env = _rendered_flag(today, "set-secrets"), _rendered_flag(today, "set-env-vars")
    web_on = variables.get("CLAUDE_WEB_SECRETS", "").casefold() == "enabled"
    preset = variables.get("CLAUDE_WEB_PRESET", "")
    added_env = f",CLAUDE_WEB_PRESET={preset}" if web_on and preset.casefold() in PRESETS else ""
    if variables.get("CLAUDE_OWN_KEYS", "").casefold() == "enabled":
        added_env += f",CLAUDE_OWN_KEYS=enabled,KMS_KEY_NAME={_kms_key_name(variables['GCP_PROJECT_ID'])}"
    added_secrets = "," + ",".join(NEW_SECRETS) if web_on else ""
    return today.replace(f"--set-secrets={secrets} ", f"--set-secrets={secrets}{added_secrets} ", 1).replace(
        f"--set-env-vars={env} ", f"--set-env-vars={env}{added_env} ", 1
    )


def _env_names(rendered: str) -> list[str]:
    return [pair.split("=", 1)[0] for pair in _rendered_flag(rendered, "set-env-vars").split(",")]


@pytest.mark.parametrize("web", WEB)
@pytest.mark.parametrize("own", OWN_OFF)
def test_own_keys_unset_or_any_other_value_adds_nothing_with_either_state_of_the_web_chat_switch(own, web):
    variables = _vars(CLAUDE_OWN_KEYS=own, CLAUDE_WEB_SECRETS=web, CLAUDE_WEB_PRESET="balanced")
    rendered = _render(_flags(), variables)

    assert rendered == _expected(variables)
    names = _env_names(rendered)
    assert "CLAUDE_OWN_KEYS" not in names and "KMS_KEY_NAME" not in names
    if web is None:
        assert rendered == _render(TODAY, variables)  # byte for byte today's


@pytest.mark.parametrize("web", WEB)
@pytest.mark.parametrize("own", OWN_ON)
def test_own_keys_enabled_adds_exactly_the_two_settings_with_either_state_of_the_web_chat_switch(own, web):
    variables = _vars(CLAUDE_OWN_KEYS=own, CLAUDE_WEB_SECRETS=web, CLAUDE_WEB_PRESET="balanced")
    rendered = _render(_flags(), variables)
    without = _render(_flags(), _vars(CLAUDE_OWN_KEYS=None, CLAUDE_WEB_SECRETS=web, CLAUDE_WEB_PRESET="balanced"))

    assert rendered == _expected(variables)
    # Exactly two more settings, at the end of the list, and no other flag or secret changed.
    assert _env_names(rendered) == [*_env_names(without), "CLAUDE_OWN_KEYS", "KMS_KEY_NAME"]
    env = dict(pair.split("=", 1) for pair in _rendered_flag(rendered, "set-env-vars").split(","))
    assert env["CLAUDE_OWN_KEYS"] == "enabled"
    assert env["KMS_KEY_NAME"] == _kms_key_name("proj")
    assert _rendered_flag(rendered, "set-secrets") == _rendered_flag(without, "set-secrets")
    strip = re.compile(r"--set-env-vars=\S*")
    assert strip.sub("", rendered) == strip.sub("", without)


@pytest.mark.parametrize("own", [*OWN_ON, *OWN_OFF])
def test_the_service_gate_is_on_exactly_when_the_deploy_says_so(own, monkeypatch):
    # The workflow compares ignoring case and without stripping; the app strips and compares exactly. They agree because
    # the service is only ever told the literal `enabled`, or nothing: whatever the Variable holds never reaches it.
    from agentic_librarian.api import claude_key

    rendered = _render(_flags(), _vars(CLAUDE_OWN_KEYS=own))
    env = dict(pair.split("=", 1) for pair in _rendered_flag(rendered, "set-env-vars").split(","))
    monkeypatch.delenv("CLAUDE_OWN_KEYS", raising=False)
    if "CLAUDE_OWN_KEYS" in env:
        monkeypatch.setenv("CLAUDE_OWN_KEYS", env["CLAUDE_OWN_KEYS"])

    assert claude_key.own_keys_on() is (own in OWN_ON)


def test_the_key_name_is_the_one_infra_creates_and_the_key_store_accepts():
    from agentic_librarian.core import claude_keys

    rendered = _render(_flags(), _vars(CLAUDE_OWN_KEYS="enabled", GCP_PROJECT_ID="some-project-1"))
    env = dict(pair.split("=", 1) for pair in _rendered_flag(rendered, "set-env-vars").split(","))
    assert claude_keys.KEY_NAME_SETTING == "KMS_KEY_NAME"
    assert env["KMS_KEY_NAME"] == _kms_key_name("some-project-1")
    # Built from the deploy's own project Variable and in the deploy's region.
    steps = yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))["jobs"]["deploy"]["steps"]
    (deploy,) = [s for s in steps if s.get("id") == "deploy"]
    assert f"/locations/{deploy['with']['region']}/" in env["KMS_KEY_NAME"]
    # The store takes it as a crypto key's name (building the store makes no KMS call).
    assert claude_keys.KeyStore(env["KMS_KEY_NAME"]).kms_key_name == env["KMS_KEY_NAME"]


def test_switching_off_removes_both_settings_because_the_whole_list_is_replaced():
    # `--set-env-vars` removes every setting not listed; an `--update-env-vars` (or `--remove-env-vars` left out) would
    # keep CLAUDE_OWN_KEYS and KMS_KEY_NAME on the service after the Variable is deleted.
    flags = _flags()
    for flag in ("--update-env-vars", "--remove-env-vars", "--clear-env-vars", "--env-vars-file", "--update-secrets"):
        assert flag not in flags
    assert flags.count("--set-env-vars=") == 1
    # The two names appear in the deploy only inside the switch's block.
    text = DEPLOY.read_text(encoding="utf-8")
    for name in ("CLAUDE_OWN_KEYS=enabled", "KMS_KEY_NAME"):
        assert text.count(name) == OWN_KEYS_BLOCK.count(name) + _comment_mentions(text, name)
    rendered = _render(flags, _vars(CLAUDE_OWN_KEYS=None))
    assert "CLAUDE_OWN_KEYS" not in rendered and "KMS_KEY_NAME" not in rendered


def _comment_mentions(text: str, name: str) -> int:
    return sum(line.count(name) for line in text.splitlines() if line.lstrip().startswith("#"))


def test_the_own_keys_block_holds_only_names():
    literals = {match.group(0) for match in re.finditer(r"'(?:[^']|'')*'", OWN_KEYS_BLOCK)}
    assert literals == {
        "'enabled'",
        "''",
        "',CLAUDE_OWN_KEYS=enabled,KMS_KEY_NAME=projects/{0}/locations/us-central1/keyRings/librarian/cryptoKeys/"
        "reader-keys'",
    }
    assert set(re.findall(r"vars\.\w+", OWN_KEYS_BLOCK)) == {"vars.CLAUDE_OWN_KEYS", "vars.GCP_PROJECT_ID"}
    assert "secrets." not in OWN_KEYS_BLOCK


def test_no_other_step_reads_or_prints_the_key_name():
    steps = yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))["jobs"]["deploy"]["steps"]
    for step in steps:
        if step.get("id") != "deploy":
            assert "KMS_KEY_NAME" not in yaml.safe_dump(step), step.get("name")


@pytest.mark.parametrize("path", [".github/workflows/deploy.yml", "Dockerfile.api"])
def test_the_deploy_never_sets_the_variables_that_make_the_kms_client_log_keys(path):
    # The key store refuses every KMS call while either is set (`logging_unsafe`): set by the deploy, every own-key turn
    # would stop; set on an older image, keys would reach the logs. Not even named in a comment, so a grep finds none.
    text = (ROOT / path).read_text(encoding="utf-8")
    for name in KMS_LOGGING_VARIABLES:
        assert name not in text, f"{name} in {path}"


@pytest.mark.parametrize("own", [None, "enabled"])
@pytest.mark.parametrize("web", WEB)
def test_the_rendered_flags_split_into_whole_pairs_in_all_four_combinations(own, web):
    rendered = _render(_flags(), _vars(CLAUDE_OWN_KEYS=own, CLAUDE_WEB_SECRETS=web, CLAUDE_WEB_PRESET="balanced"))
    for name in ("set-secrets", "set-env-vars"):
        pairs = _rendered_flag(rendered, name).split(",")
        assert all(re.fullmatch(r"[A-Z][A-Z0-9_]*=\S*", pair) for pair in pairs), name
        keys = [pair.split("=", 1)[0] for pair in pairs]
        assert len(keys) == len(set(keys)), name
        for variable in KMS_LOGGING_VARIABLES:
            assert variable not in keys


def test_the_own_key_runbook_names_the_same_variable_settings_and_key():
    runbook = (ROOT / "docs" / "runbooks" / "own-claude-key-switch-on.md").read_text(encoding="utf-8")
    for name in (
        "CLAUDE_OWN_KEYS",
        "KMS_KEY_NAME",
        "infra/14-kms.sh",
        "librarian-api-runtime",
        "reader-keys",
        "keyRings/librarian",
        "gh variable set CLAUDE_OWN_KEYS --body enabled",
        "gh variable delete CLAUDE_OWN_KEYS",
        "gh workflow run deploy.yml --ref main",
        *KMS_LOGGING_VARIABLES,
    ):
        assert name in runbook, name
