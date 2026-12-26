"""The metadata and web-identification scouts' prompts as versioned files (GH #14, ADR-096).

The move is a relocation: every prompt these scouts send, for every input in
``scout_prompt_cases``, renders byte-identical to what the f-strings on main built.
"""

from __future__ import annotations

import hashlib
import re
from importlib import resources
from pathlib import Path

import pytest

from agentic_librarian.scouts import scout_prompts, web_identify
from agentic_librarian.style_vocab.prompt_store import PromptStore
from test.unit.scout_prompt_cases import CASES

REPO = Path(__file__).resolve().parents[2]
SCOUT_PACKAGE = "agentic_librarian.scouts"
SCOUT_DIR = REPO / "src" / "agentic_librarian" / "scouts" / "prompt_files"

# sha256 of the prompt each case sent, taken from main at commit 183e103 before the move (the
# scouts/ code was unchanged on the branch it was captured from). Digests, not texts: the
# texts are in the files. Version 1 of every file is what these were captured against.
GOLDEN_SHA256 = {
    "audiobook_facts/braces": "c18646ced9a42e92edcf289432db9f03eb97ef0886be8f155527935b549f0cda",
    "audiobook_facts/empty": "2b1bd82b57f48ced8c600a7dafe2b948e429678bb91e437af0fe00e0952a5519",
    "audiobook_facts/newline": "5425d75ab0bdaf44ce0e4fdf39e1dcbe050cc740ed7c8a29eb35cacfa6ff523d",
    "audiobook_facts/non_ascii": "ba1655724c74208848c4f091b18e2e135bb3259c562e554b39234dfc47288242",
    "audiobook_facts/none": "043edadcd2c0b6e5506bf2d3d1f94780cbd52f13bb3638fbc0aea684c3d48b62",
    "audiobook_facts/plain": "74391010847b9c79d18a21976dddcb22e9a88fd02d74cae4c62ee5e5608ca602",
    "audiobook_facts/quotes": "1589ffefa3126e20eb0e7ded6a993d50eac0912881fb1d59e3f30ad44792893d",
    "audiobook_facts_json/braces": "ba71c3640a7cba38c6b9814a0f61eacb4f0e33219f86f7c5c9fa5a91bee3cb5b",
    "audiobook_facts_json/empty": "18200cda88069ac9f1852db04399335c36ff689890cb11b49f7df6086f11aa9f",
    "audiobook_facts_json/newline": "8110f48b61b4683c56146b0a22616af97ac49fd9c8992a2247c8fab154e1a827",
    "audiobook_facts_json/non_ascii": "53c8fd71cbfb72488ef6c82486212b5fe6db6255890f79be3d846e1f7ade1b61",
    "audiobook_facts_json/none": "86eca2af35525309675255f899efee81d2aa0000fa458798f424ebbb14741ada",
    "audiobook_facts_json/plain": "18b57b1f33b3ed26b5f7d9a11cd670940cdeed255fc4b8e3f1718c0def53ef78",
    "audiobook_facts_json/quotes": "fb58501a68e7a9676f79d71553d2dea8d06f0b8a03dd6e4a7c110fb5137a2521",
    "tropes/braces": "dd6b59b4148388a9b57a8e4af925edb9b361cee60e4cb48aef5e56648ec090b2",
    "tropes/empty": "2b4bddaeb90f42f37cd284e70dfbd00074f9e088d4e37b058bb7cc7dc8340219",
    "tropes/newline": "4ab127241096379140abd9232557e3e130c877fbbeaecb1a0dac058f36f46990",
    "tropes/non_ascii": "8bb817c04c85e4c9149d3e901a5977877f0a43875b11379b1da3a8fc9d494626",
    "tropes/none": "06a30ad5c4a715e94d8ab4396df0f831c458689862a372e95651703e275887d4",
    "tropes/plain": "ec615cc7f0694990ba79c82fda821ae8e3dce5e0e277a2d6100468e4453af073",
    "tropes/quotes": "0b621ca64233072feaa551255b18e5407587ed535caf6a6ec879e9e54690a0e3",
    "tropes_json/braces": "65c32cc05df3f8fd448439a635da5316c662aa6c8ded1051a08d5b443f2ca543",
    "tropes_json/empty": "10509c2867ae62042ea93fa0c5264c8e70e6f9116f75f4a64011a9024fc3dffe",
    "tropes_json/newline": "1f0e6f54fa7b7c4d16d049cb5f2eae24942fd30dc08df72f6840115e1eb5edd5",
    "tropes_json/non_ascii": "a4ced7968bf7ea5e2f5fa835c2909a7ea80f3b75175f0aa8a7d60e3fce58948f",
    "tropes_json/none": "f6d9c98f88f5232f5950f1474d1561410c81abc8ab9cea02b73551d4a2628957",
    "tropes_json/plain": "efad24483b5427f6a0ba67bcf3f24ea197a7120e15fc70fef1df4bf4ab3b1eac",
    "tropes_json/quotes": "385927fb84b8cbeabe7336f325f63c487682829c6c3560ba172c871155d36cfa",
    "web_extraction/awkward": "21a15f23a1e780e733a9daf66fdb175f0bab6d6744200985fabf47df4bf31939",
    "web_extraction/braces": "5962dddaabc55e4b12d07f2fdfee0609a8045cf899ce65a6e6e8017315d76eb7",
    "web_extraction/empty": "b5c41e34578a505af43058acb4d5fee2b78e586ecb40b0b61754aed306524958",
    "web_extraction/plain": "2e6b88081a975908f2d5d0e4044950f3c239dfd4d8155d52e21c8e26bf00ceb6",
    "web_research/braces": "f43b9f54317de7b999b9d529390971629f00feaa717ea8d5fe4858b2b5fe235d",
    "web_research/empty": "d2a7534839dec34190271fcc648539f447ea1fe290b42d786ce3566e2aa6a4a4",
    "web_research/newline": "723d5cf4932559a21efa10c4d8250723094e56df833debe51f9ab99385ec27c6",
    "web_research/non_ascii": "376234aafbe94ea83bc70776a1555d03312eb336ead33dac8458d8971a23aef2",
    "web_research/none": "7f4c291997036775b93daeae590602dc225855582e8b563179599604fa355bba",
    "web_research/plain": "83ebd767f97f83bcf1e5961de5d3e50d2d214a5aea419dddfda65eed3fe77aa2",
    "web_research/quotes": "80e66eb5ee1956449a475777c18977f65a520b66b02c1e0a6ac57fc2f6f5714d",
    "web_retry/braces": "0f282319180c2efbd692550274272b14be71e3c1f7c975ad5690b65a6cfb3887",
    "web_retry/empty": "08bb85c55b607387c47b9cfafa0fcc30277b810600fd1ce5514d5048183df8c5",
    "web_retry/newline": "2c4f1474b25c1e41f245b535dffa8414889f4533b173028e991b38f09b6c00ce",
    "web_retry/non_ascii": "548de5a9cfae41d058d81539bf36ec4d24daecd2fbb6cca34fcf9c59a1540c3b",
    "web_retry/none": "b07c802391d12beefbda2944f195343f15a975e28521cdbde14c41ce6cd22ebc",
    "web_retry/plain": "d6a1621cae058abcf36b61c15e5ed4077bef715ba8eb723087712e9729572586",
    "web_retry/quotes": "60519d79f8baa17c6359579ee8636c606f6cb0478d28b1efa46936bb69037d5f",
    # GH #300: a new prompt, captured from version 1 of its file when it was added.
    "series_order/braces": "a83edc6fff91adc9890188e061f3951bd2575d2c2d932e55bbdd2010ebc72601",
    "series_order/empty": "798aa678185eb9c11b4e0d64e9f6357e1cb93b0e8f3b76e60f3b91ff2664d5b4",
    # Re-captured when names and titles went onto one line each (its title holds a newline).
    "series_order/non_ascii": "2cd51aff4f356b4ea3833d91594aa99fbca171988cff37ad40ddaf3c60504081",
    "series_order/plain": "2bc910aec390868694679844df3a486ae6d832a73682eb279da6d31d984125ed",
}

# Which file each case's prefix renders.
_FILE_OF = {
    "audiobook_facts": scout_prompts.AUDIOBOOK_FACTS,
    "audiobook_facts_json": scout_prompts.AUDIOBOOK_FACTS_JSON,
    "tropes": scout_prompts.TROPES,
    "tropes_json": scout_prompts.TROPES_JSON,
    "web_research": scout_prompts.WEB_IDENTIFY_RESEARCH,
    "web_retry": scout_prompts.WEB_IDENTIFY_RETRY,
    "web_extraction": scout_prompts.WEB_IDENTIFY_EXTRACTION,
    "series_order": scout_prompts.SERIES_ORDER,
}


def test_every_case_has_a_golden_digest_and_every_digest_a_case():
    assert set(CASES) == set(GOLDEN_SHA256)


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_prompt_the_scout_sends_is_byte_identical_to_main(case):
    assert hashlib.sha256(CASES[case]().encode("utf-8")).hexdigest() == GOLDEN_SHA256[case]


def test_the_golden_digests_were_taken_at_version_1_of_every_file():
    """A file at a later version no longer renders the golden text; render version 1 from
    history/ instead (as the style golden cases do) before bumping one."""
    store = PromptStore(SCOUT_PACKAGE)
    assert {store.load(name).version for name in _FILE_OF.values()} == {1}


def test_every_scout_prompt_file_is_rendered_by_some_golden_case():
    assert {_FILE_OF[case.split("/")[0]] for case in CASES} == set(PromptStore(SCOUT_PACKAGE).names())


def test_the_retry_file_is_the_research_question_then_the_instruction():
    """Whole prompts, not shared fragments (ADR-079): the retry file repeats the research
    question, and must keep repeating it exactly."""
    store = PromptStore(SCOUT_PACKAGE)
    research = store.load(scout_prompts.WEB_IDENTIFY_RESEARCH).body
    retry = store.load(scout_prompts.WEB_IDENTIFY_RETRY).body
    assert retry.startswith(research + "\n\nIMPORTANT: do not answer from memory.")


def test_the_extraction_names_the_codes_genre_limit():
    assert f"at most {web_identify.MAX_GENRES} short genre names" in web_identify.extraction_prompt("note")


def test_literal_braces_in_the_files_are_not_placeholders():
    store = PromptStore(SCOUT_PACKAGE)
    assert store.load(scout_prompts.AUDIOBOOK_FACTS_JSON).placeholders() == {"title", "author"}
    assert "return an empty object {}." in store.load(scout_prompts.AUDIOBOOK_FACTS_JSON).body
    assert 'return {"tropes": []}.' in store.load(scout_prompts.TROPES_JSON).body
    assert store.load(scout_prompts.WEB_IDENTIFY_EXTRACTION).placeholders() == {"max_genres", "note"}


def test_a_value_that_looks_like_a_placeholder_is_not_expanded():
    text = web_identify.research_prompt("{author}", "{title}")
    assert 'Title: "{author}"\nAuthor: "{title}"\n' in text


def test_render_formats_values_as_the_f_strings_did():
    assert 'Title: "None"' in web_identify.research_prompt(None, "x")  # type: ignore[arg-type]
    assert "at most 5 short" in scout_prompts.render(scout_prompts.WEB_IDENTIFY_EXTRACTION, max_genres=5, note="")


# --- the files and how they ship ----------------------------------------------------------------------


def test_every_scout_prompt_file_loads_through_importlib_resources():
    """`agentic_librarian.scouts` is a namespace package (no __init__.py): importlib.resources
    still finds the folder, in the source tree and in the installed wheel."""
    folder = resources.files(SCOUT_PACKAGE).joinpath("prompt_files")
    on_disk = sorted(entry.name[: -len(".md")] for entry in folder.iterdir() if entry.name.endswith(".md"))
    assert on_disk == sorted(_FILE_OF.values())
    store = PromptStore(SCOUT_PACKAGE)
    for name in on_disk:
        assert store.load(name).body.strip()


def test_the_manifest_path_of_a_namespace_package_is_its_source_folder():
    assert PromptStore(SCOUT_PACKAGE).manifest_path() == SCOUT_DIR / "manifest.json"
    assert PromptStore(SCOUT_PACKAGE).problems() == []


def test_the_scout_prompt_files_ship_and_the_image_checks_them():
    assert SCOUT_DIR.is_dir() and (SCOUT_DIR / "manifest.json").is_file()
    workflow = (REPO / ".github" / "workflows" / "images.yml").read_text(encoding="utf-8")
    assert '"src/agentic_librarian/scouts/prompt_files/**"' in workflow
    (count,) = re.findall(r"assert len\(scout_files\) == (\d+)", workflow)
    assert int(count) == len(PromptStore(SCOUT_PACKAGE).names())
    hooks = (REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    excludes = re.findall(r"^\s+exclude: (.+)$", hooks, re.MULTILINE)
    assert len(excludes) == 2
    for pattern in excludes:
        assert re.search(pattern, "src/agentic_librarian/scouts/prompt_files/tropes.md")
