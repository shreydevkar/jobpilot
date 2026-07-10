import pytest

from jobpilot.tailor import answers

JOB = {
    "id": 1,
    "company": "Anthropic",
    "title": "Data Scientist, GTM",
    "description": "We use Kubernetes and Snowflake. Our mission is reliable, interpretable AI. Claude is our model.",
}

RESUME = {
    "header": {"name": "Test Candidate"},
    "experience": [{
        "company": "Centrum India", "title": "Project Finance Summer Analyst", "dates": "Jul 2025 - Aug 2025",
        "bullets": [{"text": "Built a 20-year financial model for a BESS project using Python and Excel."}],
    }],
    "projects": [{
        "name": "GridOS", "dates": "Apr 2026",
        "bullets": [{"text": "Deterministic AI spreadsheet engine with an AST collision resolver."}],
    }],
    "skills": {"languages": {"strong": ["Python", "SQL"]}},
}

VOICE = {
    "motivations": ["I build determinism layers because the number has to be real."],
    "stories": [{"id": "gate", "text": "I built a quality gate that rejects invented skills."}],
    "avoid": ["Never say passionate."],
    "tone": "Plain and direct.",
}


# --- word targets ----------------------------------------------------------

@pytest.mark.parametrize("question, expected", [
    ("Why Anthropic? (great answers are often 200-400 words)", (200, 400)),
    ("Tell us why. 150 to 250 words please.", (150, 250)),
    ("Describe a project. Maximum 500 words.", (300, 500)),
    ("Your answer, no more than 100 words", (60, 100)),  # min must never exceed max
    ("Say something. At least 300 words.", (300, 600)),
    ("Why do you want to work here?", (answers.DEFAULT_WORD_MIN, answers.DEFAULT_WORD_MAX)),
])
def test_word_target(question, expected):
    assert answers.word_target(question) == expected


def test_word_target_ignores_absurd_limits():
    assert answers.word_target("Answer in 99999 words") == (answers.DEFAULT_WORD_MIN, answers.DEFAULT_WORD_MAX)


# --- the gate --------------------------------------------------------------

def test_technology_from_the_posting_is_not_grounded():
    """The core property. The JD asks for Kubernetes; claiming it is still a fabrication."""
    text = "At Centrum I used Kubernetes to deploy the model."
    claims = answers.verify(text, RESUME, VOICE, JOB)
    assert any(c.text == "kubernetes" and c.kind == "technology" for c in claims)


def test_technology_present_in_resume_is_grounded():
    text = "At Centrum I used Python and Excel to build the model."
    assert answers.verify(text, RESUME, VOICE, JOB) == []


def test_invented_metric_is_flagged():
    text = "At Centrum I built a model that improved returns by 47%."
    claims = answers.verify(text, RESUME, VOICE, JOB)
    assert any(c.kind == "metric" and "47" in c.text for c in claims)


def test_metric_present_in_resume_is_grounded():
    text = "At Centrum I built a 20-year financial model."
    assert answers.verify(text, RESUME, VOICE, JOB) == []


def test_invented_entity_is_flagged():
    text = "My time at Goldman Sachs taught me rigor."
    claims = answers.verify(text, RESUME, VOICE, JOB)
    flagged = {c.text for c in claims if c.kind == "entity"}
    assert "Goldman" in flagged and "Sachs" in flagged


def test_company_and_product_names_from_the_posting_are_allowed():
    """Naming the company's own product is not a claim about the candidate."""
    text = "I want to work on Claude at Anthropic because the number has to be real."
    entities = [c for c in answers.verify(text, RESUME, VOICE, JOB) if c.kind == "entity"]
    assert entities == []


def test_sentence_initial_capitals_are_not_entities():
    text = "Finance taught me rigor. Python is my main language. Reliability matters."
    entities = [c for c in answers.verify(text, RESUME, VOICE, JOB) if c.kind == "entity"]
    assert entities == []


def test_voice_file_grounds_its_own_claims():
    text = "I build determinism layers because the number has to be real."
    assert answers.verify(text, RESUME, VOICE, JOB) == []


# --- annotation ------------------------------------------------------------

def test_annotate_marks_each_claim_once():
    text = "I used Kubernetes at Goldman."
    claims = answers.verify(text, RESUME, VOICE, JOB)
    marked = answers.annotate(text, claims)
    assert marked.count(answers.MARKER) == len(claims)
    assert f"Kubernetes {answers.MARKER}" in marked
    assert f"Goldman {answers.MARKER}" in marked


def test_annotate_never_drops_a_claim_it_cannot_locate():
    """A normalised metric ('3,000' -> '3000') may not match the literal text."""
    marked = answers.annotate("Reached 3,000 users.", [answers.Claim("3000", "metric")])
    assert answers.MARKER in marked


def test_clean_answer_is_left_untouched():
    assert answers.annotate("A grounded sentence.", []) == "A grounded sentence."


# --- generation ------------------------------------------------------------

class FakeCLI:
    def __init__(self, response):
        self.response = response
        self.prompts = []

    def ask(self, prompt, tier="fast"):
        self.prompts.append((prompt, tier))
        return self.response


def test_generate_refuses_without_a_voice_file():
    with pytest.raises(answers.AnswerError, match="voice.yaml"):
        answers.generate("Why us?", JOB, RESUME, {}, FakeCLI("x"))


def test_generate_strips_markdown_and_wrapping_quotes():
    cli = FakeCLI('"**I build determinism layers.**"')
    answer = answers.generate("Why us?", JOB, RESUME, VOICE, cli)
    assert answer.clean == "I build determinism layers."
    assert answer.ok


def test_generate_uses_the_default_tier_and_carries_the_avoid_rules():
    cli = FakeCLI("I build determinism layers.")
    answers.generate("Why us? (200-400 words)", JOB, RESUME, VOICE, cli)
    prompt, tier = cli.prompts[0]
    assert tier == "default"
    assert "Never say passionate." in prompt
    assert "between 200 and 400 words" in prompt
    assert "<<<JD_START>>>" in prompt and "<<<QUESTION_START>>>" in prompt


def test_generate_flags_a_fabricating_model():
    cli = FakeCLI("I deployed Kubernetes clusters at Goldman Sachs.")
    answer = answers.generate("Why us?", JOB, RESUME, VOICE, cli)
    assert not answer.ok
    assert answers.MARKER in answer.text
    assert answers.MARKER not in answer.clean  # clean stays pristine


def test_generate_rejects_an_empty_response():
    with pytest.raises(answers.AnswerError, match="empty answer"):
        answers.generate("Why us?", JOB, RESUME, VOICE, FakeCLI("   "))


# --- persistence round-trip ------------------------------------------------

def test_save_and_load_round_trip(tmp_path):
    drafted = [
        answers.Answer(question="Why Anthropic?", clean="Because.", text="Because."),
        answers.Answer(question="Tell us more.", clean="More.", text=f"More. {answers.MARKER}",
                       unverified=[answers.Claim("Goldman", "entity")]),
    ]
    path = answers.save(JOB, drafted, base_dir=tmp_path)
    assert path.exists()

    loaded = answers.load(JOB, base_dir=tmp_path)
    assert loaded[answers.normalize_question("Why Anthropic?")] == "Because."
    assert loaded[answers.normalize_question("Tell us more.")] == f"More. {answers.MARKER}"


def test_load_is_empty_when_no_file(tmp_path):
    assert answers.load(JOB, base_dir=tmp_path) == {}


def test_load_survives_user_edits(tmp_path):
    answers.save(JOB, [answers.Answer(question="Why Anthropic?", clean="Draft.", text="Draft.")], base_dir=tmp_path)
    path = answers.path_for(JOB, base_dir=tmp_path)
    path.write_text(path.read_text(encoding="utf-8").replace("Draft.", "My own words."), encoding="utf-8")

    loaded = answers.load(JOB, base_dir=tmp_path)
    assert loaded[answers.normalize_question("Why Anthropic?")] == "My own words."


RL_JOB = {**JOB, "id": 2, "title": "Research Engineer, Machine Learning (RL Velocity)"}


@pytest.mark.parametrize("text, title, expected", [
    ("I care about reliability and traceable numbers.", "Data Scientist, GTM", True),
    ("RL Velocity owns the reliability of the stack.", "Research Engineer (RL Velocity)", False),
    ("I want to work on GTM analytics.", "Data Scientist, GTM", False),
    # Generic title words distinguish nothing; they must not block reuse.
    ("I am a data scientist at heart, and an engineer.", "Data Scientist", True),
])
def test_is_company_level(text, title, expected):
    assert answers.is_company_level(text, title) is expected


def test_promote_stores_only_role_agnostic_answers(tmp_path):
    drafted = [
        answers.Answer(question="Why Anthropic?", clean="The number has to be real.",
                       text="The number has to be real."),
        answers.Answer(question="Why this team?", clean="RL Velocity owns the training stack.",
                       text="RL Velocity owns the training stack."),
    ]
    promoted = answers.promote_to_company(RL_JOB, drafted, base_dir=tmp_path)
    assert promoted == ["Why Anthropic?"]

    stored = answers.load_company(RL_JOB, base_dir=tmp_path)
    assert stored[answers.normalize_question("Why Anthropic?")] == "The number has to be real."
    assert answers.normalize_question("Why this team?") not in stored


def test_promote_never_stores_an_unverified_answer(tmp_path):
    drafted = [answers.Answer(question="Why Anthropic?", clean="I used Kubernetes.",
                              text=f"I used Kubernetes {answers.MARKER}.",
                              unverified=[answers.Claim("kubernetes", "technology")])]
    assert answers.promote_to_company(JOB, drafted, base_dir=tmp_path) == []
    assert answers.load_company(JOB, base_dir=tmp_path) == {}


def test_promote_never_overwrites_a_hand_edited_company_answer(tmp_path):
    first = [answers.Answer(question="Why Anthropic?", clean="Draft one.", text="Draft one.")]
    answers.promote_to_company(JOB, first, base_dir=tmp_path)

    path = answers.company_path(JOB, base_dir=tmp_path)
    path.write_text(path.read_text(encoding="utf-8").replace("Draft one.", "My words."), encoding="utf-8")

    second = [answers.Answer(question="Why Anthropic?", clean="Draft two.", text="Draft two.")]
    assert answers.promote_to_company(JOB, second, base_dir=tmp_path) == []
    assert answers.load_company(JOB, base_dir=tmp_path)[answers.normalize_question("Why Anthropic?")] == "My words."


def test_company_store_preserves_original_question_casing(tmp_path):
    answers.promote_to_company(JOB, [answers.Answer(question="Why Anthropic?", clean="X y z.", text="X y z.")],
                               base_dir=tmp_path)
    assert "## Q: Why Anthropic?" in answers.company_path(JOB, base_dir=tmp_path).read_text(encoding="utf-8")


# --- batched generation ----------------------------------------------------

class BatchCLI:
    def __init__(self, payload, raises=None):
        self.payload = payload
        self.raises = raises
        self.json_calls = 0
        self.text_calls = 0

    def ask(self, prompt, tier="fast"):
        self.text_calls += 1
        return "A per-question fallback answer, grounded in determinism layers."

    def ask_json(self, prompt, tier="fast"):
        self.json_calls += 1
        if self.raises:
            raise self.raises
        return self.payload


def test_generate_many_uses_one_call():
    cli = BatchCLI([{"index": 0, "text": "First answer."}, {"index": 1, "text": "Second answer."}])
    out = answers.generate_many(["Why us?", "Tell us about a project."], JOB, RESUME, VOICE, cli)
    assert cli.json_calls == 1 and cli.text_calls == 0
    assert [a.clean for a in out] == ["First answer.", "Second answer."]


def test_generate_many_gates_each_answer_independently():
    cli = BatchCLI([{"index": 0, "text": "I used Kubernetes."}, {"index": 1, "text": "Clean answer."}])
    out = answers.generate_many(["Why us?", "And?"], JOB, RESUME, VOICE, cli)
    assert not out[0].ok and answers.MARKER in out[0].text
    assert out[1].ok


def test_generate_many_falls_back_for_a_missing_index():
    cli = BatchCLI([{"index": 0, "text": "Only the first came back."}])
    out = answers.generate_many(["Why us?", "And?"], JOB, RESUME, VOICE, cli)
    assert cli.json_calls == 1 and cli.text_calls == 1   # only the gap was retried
    assert len(out) == 2


def test_generate_many_falls_back_on_malformed_json():
    import json as _json
    cli = BatchCLI(None, raises=_json.JSONDecodeError("bad", "doc", 0))
    out = answers.generate_many(["Why us?", "And?"], JOB, RESUME, VOICE, cli)
    assert cli.text_calls == 2
    assert len(out) == 2


def test_generate_many_propagates_quota_exhaustion():
    from jobpilot.llm import QuotaExhausted
    cli = BatchCLI(None, raises=QuotaExhausted("window hit"))
    with pytest.raises(QuotaExhausted):
        answers.generate_many(["Why us?", "And?"], JOB, RESUME, VOICE, cli)
    assert cli.text_calls == 0


def test_generate_many_single_question_uses_the_simple_prompt():
    cli = BatchCLI([])
    answers.generate_many(["Why us?"], JOB, RESUME, VOICE, cli)
    assert cli.json_calls == 0 and cli.text_calls == 1


def test_normalize_question_matches_label_drift():
    assert answers.normalize_question("**Why Anthropic?*** ") == answers.normalize_question("Why  Anthropic?")


def test_saved_markdown_warns_about_unverified_claims(tmp_path):
    drafted = [answers.Answer(question="Q?", clean="A", text=f"A {answers.MARKER}",
                              unverified=[answers.Claim("kubernetes", "technology")])]
    text = answers.save(JOB, drafted, base_dir=tmp_path).read_text(encoding="utf-8")
    assert "1 unverified claim" in text
    assert "technology: kubernetes" in text
