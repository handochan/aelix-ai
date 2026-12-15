"""The catalog values a maintainer corrected BY HAND, pinned so a refresh cannot revert them.

``models_generated.json`` is not a snapshot of upstream. It is a **corrected
fork** of one: 41 field edits over six hand-written commits, each with a sourced
rationale in its commit body — and nowhere else. The JSON has no comments, there
is no ADR, and until this file existed only ONE of those corrections had a test.

MEASURED, and it is the whole reason this file exists: reverting all fourteen
``openai-codex`` context windows to the stale ``272000`` that commit ``f422ae9``
explicitly corrected leaves the full suite GREEN — 9026 passed. The commit
message says "stale 272K → real per-model values"; nothing checked.

So a refresh from upstream — by hand or by a future generator — would silently
put the wrong numbers back, and the only symptom would be a context meter that
is wrong by 2-4x on the models people actually code with.

WHAT BELONGS HERE. A value this repo chose that DIFFERS from what upstream says,
where getting it wrong is user-visible. Not a mirror of the catalog: adding a
model does not belong here, and neither does a value nobody deliberated.
"""

from __future__ import annotations

import pytest
from aelix_ai.models import get_supported_thinking_levels
from aelix_ai.models_generated import MODELS
from aelix_ai.streaming import Model


def _row(provider: str, model_id: str) -> Model:
    assert provider in MODELS, f"provider {provider!r} vanished from the catalog"
    assert model_id in MODELS[provider], (
        f"{provider}/{model_id} vanished from the catalog — if that was "
        "deliberate, delete its pin here in the same commit"
    )
    return MODELS[provider][model_id]


# === f422ae9 — "correct openai-codex context windows" ======================
#
# The catalog carried a flat contextWindow 272000 for every codex model. The
# commit corrected them against the canonical source and verified end-to-end
# that the harness context meter then reported 400K / 1.05M.
_CODEX_CONTEXT = {
    "gpt-5.1": 400000,
    "gpt-5.1-codex-max": 400000,
    "gpt-5.1-codex-mini": 400000,
    "gpt-5.2": 400000,
    "gpt-5.2-codex": 400000,
    "gpt-5.3-codex": 400000,
    "gpt-5.4": 1050000,
    "gpt-5.4-mini": 400000,
    "gpt-5.5": 1050000,
}


@pytest.mark.parametrize(("model_id", "expected"), sorted(_CODEX_CONTEXT.items()))
def test_openai_codex_context_windows_stay_corrected(
    model_id: str, expected: int
) -> None:
    assert _row("openai-codex", model_id).context_window == expected, (
        f"openai-codex/{model_id} is back to a stale context window. This value "
        "was corrected by hand in f422ae9 against the canonical source; a "
        "refresh must not overwrite it."
    )


def test_the_codex_spark_output_cap_is_not_mirroring_its_context() -> None:
    """759fae9: ``maxTokens`` had been copied from ``contextWindow``."""

    assert _row("openai-codex", "gpt-5.3-codex-spark").max_tokens == 32000


# === 23b98e4 — the canonical providers, not the mirrors ====================
#
# The commit's own reasoning: take the number from the canonical provider, "NOT
# the azure/copilot mirrors, which lag and would regress e.g. azure gpt-5
# 400K->272K".
@pytest.mark.parametrize(
    ("provider", "model_id", "expected"),
    [
        ("openai", "gpt-5-chat-latest", 400000),
        ("openai", "gpt-5.4", 1050000),
        ("openai", "gpt-5.5", 1050000),
        ("azure-openai-responses", "gpt-5.4", 1050000),
        ("azure-openai-responses", "gpt-5.5", 1050000),
        ("anthropic", "claude-sonnet-4-5", 1000000),
    ],
)
def test_canonical_context_windows_stay_corrected(
    provider: str, model_id: str, expected: int
) -> None:
    assert _row(provider, model_id).context_window == expected


# === 759fae9 — the Copilot Claude normalisation ============================


def test_every_copilot_claude_model_reports_the_documented_cap() -> None:
    """One number, uniformly, because Copilot's cap is the seat's not the model's.

    The commit replaced an inconsistent 144K/160K/1M mix with the documented
    200K. Asserted over ALL of them rather than a sample: the defect it fixed
    was precisely that they disagreed with each other, so a per-model pin would
    let the next one drift in unnoticed.
    """

    claude = {
        model_id: row.context_window
        for model_id, row in MODELS["github-copilot"].items()
        if "claude" in model_id
    }
    assert len(claude) >= 9, f"only {len(claude)} Copilot Claude models — bad scan"
    assert set(claude.values()) == {200000}, (
        f"Copilot Claude context windows disagree again: {sorted(set(claude.values()))}. "
        "Upstream serves 1000000 for several of these; 200000 is the documented "
        "Copilot cap and was normalised deliberately in 759fae9."
    )


def test_a_copilot_seat_is_never_priced_per_token() -> None:
    """The correction NO commit message mentions, and the easiest to lose.

    A GitHub Copilot seat is a subscription; usage is not billed per token. The
    catalog has carried zero costs for every Copilot model since the provider
    was added — 26 rows, invariant across every commit that touched the file.
    Upstream prices them (models.dev gives claude-opus-4.8 5.0/25.0), so a
    refresh would invent charges the user does not pay and `/cost` would report
    money that was never spent.
    """

    priced = {
        model_id: row.cost
        for model_id, row in MODELS["github-copilot"].items()
        if any(
            getattr(row.cost, field, 0)
            for field in ("input", "output", "cache_read", "cache_write")
        )
    }
    assert not priced, f"Copilot models acquired per-token pricing: {sorted(priced)}"


# === the flagships added by hand, and why their numbers are what they are ==


def test_the_current_flagships_are_selectable() -> None:
    """A user cannot pick a model that is not in the catalog.

    These were added by hand from the canonical source because the catalog has
    no refresh pipeline yet (#172). The point of pinning them is not the
    numbers — it is that a future regeneration which DROPS them fails here
    instead of silently shrinking what a user can select.
    """

    for provider, model_id in (
        ("anthropic", "claude-opus-5"),
        ("github-copilot", "claude-opus-5"),
        ("google", "gemini-3.6-flash"),
        ("google", "gemini-3.7-flash"),
    ):
        row = _row(provider, model_id)
        assert row.provider == provider
        assert row.context_window > 0
        assert row.max_tokens > 0


def test_the_copilot_flagship_follows_the_copilot_conventions_not_upstream() -> None:
    """The row most likely to be "corrected" back to upstream by someone helpful.

    models.dev serves ``claude-opus-5`` on github-copilot with contextWindow
    1000000 and real per-token pricing. Both are wrong for this product: the
    Copilot cap is 200000 (759fae9) and a seat is not metered.
    """

    row = _row("github-copilot", "claude-opus-5")
    assert row.context_window == 200000
    assert (row.cost.input, row.cost.output) == (0, 0)
    assert (row.cost.cache_read, row.cost.cache_write) == (0, 0)
    # It inherits the sibling's transport, which is what makes it actually run.
    sibling = _row("github-copilot", "claude-opus-4.8")
    assert row.api == sibling.api
    assert row.base_url == sibling.base_url
    assert row.headers == sibling.headers


def test_the_anthropic_flagship_keeps_its_full_context() -> None:
    """The direct-API row, where the Copilot cap does NOT apply.

    Same model id on two providers with two different correct answers is
    exactly the kind of thing a bulk refresh flattens.
    """

    assert _row("anthropic", "claude-opus-5").context_window == 1000000
    assert _row("anthropic", "claude-opus-5").cost.input > 0


# === thinkingLevelMap copied by hand onto the 2026-09-08 refresh's flagships ==


_FLOOR_397: dict[tuple[str, str], tuple[str, ...]] = {("openai", "gpt-6-astra"): ("minimal",)}
"""The levels #397's floor hides on a flagship and not on its predecessor."""


@pytest.mark.parametrize(
    ("provider", "model_id", "sibling"),
    [
        ("anthropic", "claude-fable-5-1", "claude-fable-5"),
        ("github-copilot", "claude-fable-5.1", "claude-fable-5"),
        ("google", "gemini-3.8-flash", "gemini-3.5-flash"),
        ("google-vertex", "gemini-3.8-flash", "gemini-3.5-flash"),
        ("openai", "gpt-6-astra", "gpt-5.5"),
        ("opencode", "gpt-6-astra", "gpt-5.5"),
        ("openrouter", "openai/gpt-6-astra", "openai/gpt-5.5"),
        ("openrouter", "openai/gpt-6-astra-pro", "openai/gpt-5.5-pro"),
        ("vercel-ai-gateway", "openai/gpt-6-astra", "openai/gpt-5.5"),
        # The 2026-11-25 fold-back: Claude Fable 5.2 arrived with no map on
        # every wire but OpenRouter's; it takes its Fable 5.1 twin's, as
        # pi.dev's anthropic and github-copilot rows do.
        ("amazon-bedrock", "anthropic.claude-fable-5-2", "anthropic.claude-fable-5-1"),
        ("amazon-bedrock", "us.anthropic.claude-fable-5-2", "us.anthropic.claude-fable-5-1"),
        ("amazon-bedrock", "global.anthropic.claude-fable-5-2", "global.anthropic.claude-fable-5-1"),
        ("anthropic", "claude-fable-5-2", "claude-fable-5-1"),
        ("github-copilot", "claude-fable-5.2", "claude-fable-5.1"),
        ("opencode", "claude-fable-5-2", "claude-fable-5-1"),
        ("vercel-ai-gateway", "anthropic/claude-fable-5.2", "anthropic/claude-fable-5.1"),
        ("vercel-ai-gateway", "anthropic/claude-fable-5.2-fast", "anthropic/claude-fable-5.1"),
    ],
)
def test_a_new_flagship_maps_thinking_levels_like_its_predecessor(
    provider: str, model_id: str, sibling: str
) -> None:
    """``xhigh`` reaches the new flagship, because its predecessor's map was copied.

    models.dev carries no ``thinkingLevelMap``, so ``scripts/refresh_catalog.py``
    added every new row WITHOUT one (since #172 it derives a map from upstream's
    effort lists where pi would, ADR-0264 §7 Q2, and still none where nothing
    covers the row) — and a reasoning model without a map has no
    ``xhigh`` at all (``get_supported_thinking_levels`` treats a missing
    ``xhigh`` key as unsupported). Measured on the 2026-09-08 refresh: the
    102 added rows all landed mapless, so ``claude-fable-5-1`` would have
    clamped ``xhigh`` down to ``high`` while ``claude-fable-5`` next to it kept
    ``xhigh``. The map was copied from the nearest predecessor on the same
    provider, by hand, for these nine rows; the rows whose predecessor has no
    map (bedrock, opencode's claude, the aggregators' anthropic/google rows)
    were left alone, because there was nothing sourced to copy.

    The pin is equality with the sibling, not the literal map: if the
    predecessor's map is corrected later, the flagship must move with it.

    Two keys may differ, each only one way. #433: pi gives ``gpt-6`` rows a
    ``max`` level its ``gpt-5.5`` predecessor does not have
    (``supportsOpenAiMax``, ``generate-models.ts:600-607`` at
    ``pi@fdce48eb4``), so on those rows the flagship carries
    ``"max": "max"`` on top of the copied map. #507: the flagship may hide
    ``off`` where its predecessor sends ``none``. ``gpt-6-astra`` takes no
    ``none`` — models.dev's effort list for it does not list ``none``,
    OpenRouter marks it mandatory, and pi's rule says "GPT-6 Astra and GPT-6.1
    Sol reject reasoning.effort "none"" (``generate-models.ts:1080`` at
    ``pi@b84d5d1bc``). On OpenRouter the missing key was a 400 (MEASURED on
    ``0dee85d0``); on ``openai`` the copied ``"off": "none"`` sent the same
    value, unmeasured there (the test key has no credits). #397: under a hidden
    ``off``, ``openai``'s flagship also hides ``minimal``, which its effort list
    leaves out, so a fitted ``off`` lands on ``low`` (``floor-397-fills.json``);
    ``opencode``'s predecessor hides it too, so the two rows still agree there.
    """

    row = _row(provider, model_id)
    assert row.reasoning, f"{provider}/{model_id} is no longer a reasoning model"
    assert row.thinking_level_map is not None, (
        f"{provider}/{model_id} lost its thinkingLevelMap — a refresh reverted it"
    )
    flagship = dict(row.thinking_level_map)
    predecessor = dict(_row(provider, sibling).thinking_level_map or {})
    pi_gives_max = "gpt-6" in model_id and row.api in (
        "openai-responses",
        "azure-openai-responses",
        "openai-codex-responses",
        "openai-completions",
    )
    if pi_gives_max:
        assert flagship.pop("max") == "max", f"{provider}/{model_id} lost pi's max level"
    if "off" in flagship and flagship["off"] is None:
        for level in _FLOOR_397.get((provider, model_id), ()):
            assert flagship.pop(level) is None, f"{provider}/{model_id} lost #397's {level} floor"
        if predecessor.get("off", "none") is not None:
            del flagship["off"]
            predecessor.pop("off", None)
    assert flagship == predecessor


def test_sonnet_5_does_not_declare_thinking_off_unsupported() -> None:
    """``claude-sonnet-5`` accepts ``thinking: {"type": "disabled"}``; the catalog said it did not.

    models.dev ships ``thinkingLevelMap.off: null`` on three anthropic rows.
    Measured against ``api.anthropic.com`` on 2026-09-09, that is right for two
    of them and wrong for this one: ``claude-fable-5`` and ``claude-fable-5-1``
    reject the disabled shape outright (*"thinking.type.disabled" is not
    supported for this model*), while ``claude-sonnet-5`` answered normally
    through it.

    The declaration is not cosmetic. #258 made the request agree with the
    catalog, so while this row claimed "off" was unsupported, a user selecting
    **off** was sent ``adaptive`` at the row's lowest effort — billed reasoning
    they had asked not to have. Dropping the key restores "off" to the picker
    and sends ``disabled``, which is what the endpoint accepts.

    Pinned because a refresh from upstream would put the null back.
    """

    row = _row("anthropic", "claude-sonnet-5")
    thinking_map = row.thinking_level_map or {}
    assert "off" not in thinking_map, (
        "claude-sonnet-5 declares thinking-off unsupported again; it accepts "
        "the disabled shape, and the declaration costs the user billed reasoning"
    )
    assert "off" in get_supported_thinking_levels(row)
    # The two rows the same upstream field is RIGHT about keep their null.
    for fable in ("claude-fable-5", "claude-fable-5-1"):
        assert (_row("anthropic", fable).thinking_level_map or {})["off"] is None


# === the #172 fold-back of 2026-10-27 — what the generator inherited wrong ===
#
# The fold-back's rows take their transport from a sibling already in the
# catalog (ADR-0232) and their map from OpenRouter or models.dev (ADR-0264 §7
# Q2). Its residual risk is the first model of a wire a provider had not used
# for that family; the review measured these and corrected them by hand.


def test_copilot_rows_copilot_serves_on_responses_only_ride_the_responses_api() -> None:
    """Copilot's own ``GET /models`` lists ``grok-4.6``, ``grok-4.7`` and
    ``mai-code-1.1-flash`` with only ``/responses`` among their
    ``supported_endpoints``. On ``/chat/completions``, the transport all three
    carried, ``grok-4.7`` and ``mai-code-1.1-flash`` answered 400 *"not
    accessible via the /chat/completions endpoint"*; on ``/responses`` they
    answered (``grok-4.7`` at the default level, ``minimal``, ``low`` and
    ``high``). ``grok-4.6`` and ``mai-code-1.1-flash`` shipped with the wrong
    wire; the fold-back review found them against that listing, in which they
    were the only rows that disagreed."""

    for model_id in ("grok-4.6", "grok-4.7", "mai-code-1.1-flash"):
        row = _row("github-copilot", model_id)
        assert row.api == "openai-responses", (model_id, row.api)


_HAIKU_55 = (
    ("anthropic", "claude-haiku-5-5"),
    ("github-copilot", "claude-haiku-5.5"),
    ("opencode", "claude-haiku-5-5"),
    ("opencode-go", "claude-haiku-5-5"),
    ("vercel-ai-gateway", "anthropic/claude-haiku-5.5"),
)


@pytest.mark.parametrize(("provider", "model_id"), _HAIKU_55)
def test_claude_haiku_5_5_thinks_adaptively(provider: str, model_id: str) -> None:
    """The adaptive family fallback names opus, sonnet and fable, not haiku, so
    without the flag ``anthropic/claude-haiku-5-5`` at ``high`` was sent a
    budget and answered 400 *"thinking.type.enabled is not supported for this
    model"*. With it: off and minimal through max answered. pi.dev ships the
    flag on its anthropic and github-copilot rows."""

    from aelix_ai.providers._anthropic_transforms import supports_adaptive_thinking

    row = _row(provider, model_id)
    assert row.api == "anthropic-messages"
    assert (row.compat or {}).get("forceAdaptiveThinking") is True
    # pi.dev's rows, and the shipped claude-opus-5 rows: no temperature beside
    # adaptive thinking (review round 1).
    assert (row.compat or {}).get("supportsTemperature") is False
    assert supports_adaptive_thinking(row)
    levels = get_supported_thinking_levels(row)
    assert {"off", "xhigh", "max"} <= set(levels), levels


_OPUS_SONNET_55 = (
    ("anthropic", "claude-opus-5-5"),
    ("anthropic", "claude-sonnet-5-5"),
    ("github-copilot", "claude-opus-5.5"),
    ("github-copilot", "claude-sonnet-5.5"),
    ("opencode", "claude-opus-5-5"),
    ("opencode", "claude-sonnet-5-5"),
    ("vercel-ai-gateway", "anthropic/claude-opus-5.5"),
    ("vercel-ai-gateway", "anthropic/claude-opus-5.5-fast"),
    ("vercel-ai-gateway", "anthropic/claude-sonnet-5.5"),
)


@pytest.mark.parametrize(("provider", "model_id"), _OPUS_SONNET_55)
def test_claude_opus_and_sonnet_5_5_do_not_offer_off(provider: str, model_id: str) -> None:
    """Both refuse thinking off. With no ``--thinking``,
    ``anthropic/claude-opus-5-5`` answered 400 *'"thinking.type.disabled" is
    not supported'*, and ``anthropic/claude-sonnet-5-5`` and
    ``github-copilot/claude-sonnet-5.5`` a 400 *'To turn thinking off on this
    model, send "thinking": {"type": "between_tools"}'*. Hiding off, as pi.dev's
    rows do, fits a launch with no level onto ``low``. Measured after: no
    level, ``--thinking off``, ``low``, ``high`` and ``max`` all answered."""

    row = _row(provider, model_id)
    levels = get_supported_thinking_levels(row)
    assert "off" not in levels, levels
    assert levels[0] == "low" and levels[-1] == "max", levels
    assert (row.compat or {}).get("supportsTemperature") is False  # pi.dev's rows (round 1)


def test_opencode_go_claude_haiku_5_5_is_not_on_a_qwen_transport() -> None:
    """It inherited a qwen sibling's ``openai-completions`` transport with
    ``thinkingFormat: "qwen"``. pi.dev puts it on ``anthropic-messages``, and
    opencode-go's one shipped ``anthropic-messages`` row (``minimax-m2.5``) is
    served from ``https://opencode.ai/zen/go``. Unmeasured: no opencode key.
    Kept rather than dropped, because a generator run would propose a dropped
    id again with the same transport."""

    row = _row("opencode-go", "claude-haiku-5-5")
    assert row.api == "anthropic-messages"
    assert row.base_url == _row("opencode-go", "minimax-m2.5").base_url == "https://opencode.ai/zen/go"
    assert "thinkingFormat" not in (row.compat or {})


def test_every_bedrock_eu_profile_is_served_from_an_eu_region() -> None:
    """``eu.*`` inference profiles are called in an EU region; the shipped
    ``eu.*`` rows and pi.dev say ``eu-central-1``. Five rows the fold-back added
    inherited ``us-east-1`` from a sibling. Asserted over all of them, as the
    Copilot cap above is: the defect is that they disagreed."""

    eu = {k: r.base_url for k, r in MODELS["amazon-bedrock"].items() if k.startswith("eu.")}
    assert len(eu) >= 19, f"only {len(eu)} eu.* rows — bad scan"
    assert set(eu.values()) == {"https://bedrock-runtime.eu-central-1.amazonaws.com"}, eu


@pytest.mark.parametrize("provider", ["minimax", "minimax-cn"])
@pytest.mark.parametrize("model_id", ["MiniMax-M3.1-Flash", "MiniMax-M4", "MiniMax-M4-Highspeed"])
def test_minimax_m3_1_flash_and_m4_are_adaptive_where_their_predecessors_are_not(
    provider: str, model_id: str
) -> None:
    """Review round 1. Without the flag it was sent ``thinking: disabled`` with
    no level and a 16384-token budget at ``high``. pi.dev's rows carry
    ``forceAdaptiveThinking`` and hide ``off``/``minimal``, and models.dev lists
    ``low`` to ``max``; the shipped M3 and M2.x rows are budget rows in both.
    Unmeasured: no MiniMax key.

    The 2026-12-13 fold-back: ``MiniMax-M4`` arrived the same way, a budget row
    with no map, while pi.dev's rows carry the flag and M3.1 Flash's map and
    models.dev lists ``low`` to ``max`` with no toggle. It takes M3.1 Flash's
    flag and map. models.dev says it takes no temperature; the adapter never
    sends one here, because thinking is never disabled on this row.

    The 2026-12-15 fold-back: ``MiniMax-M4-Highspeed`` inherited M4's flag but
    no map, so it offered ``off`` (sent as ``thinking: disabled``) and
    ``minimal`` and neither ``xhigh`` nor ``max``. models.dev lists ``low`` to
    ``max`` with no toggle and pi.dev's rows carry M4's map; it takes M4's."""

    from aelix_ai.providers._anthropic_transforms import supports_adaptive_thinking

    row = _row(provider, model_id)
    assert supports_adaptive_thinking(row)
    assert get_supported_thinking_levels(row) == ["low", "medium", "high", "xhigh", "max"]
    assert not supports_adaptive_thinking(_row(provider, "MiniMax-M3"))


def test_deepseek_flash_offers_deepseeks_tiers() -> None:
    """Review round 1. It came with no map, so it offered ``minimal`` and
    ``medium``. DeepSeek's API takes ``high`` and ``max``, and ``low`` on Flash
    (ADR-0266's measurement over the map-less V4 rows); that is the shipped
    ``deepseek-v4-flash-vision-exp`` map and pi.dev's row. Unmeasured: no
    DeepSeek key."""

    row = _row("deepseek", "deepseek-flash")
    assert get_supported_thinking_levels(row) == ["off", "low", "high", "max"]


_OPENCODE_RESPONSES = (
    "grok-4.5",
    "grok-4.6",
    "grok-4.7",
    "grok-build-0.1",
    "muse-spark-1.2",
    "muse-spark-1.3",
    "muse-wonder-1.0",
    "muse-spark-1.2-contributor-free",
    "muse-spark-1.3-contributor-free",
    # The 2026-11-25 fold-back: npm ``@ai-sdk/openai``, inherited
    # ``openai-completions`` from ``ll-alpha-free``; the only added opencode
    # row whose wire disagreed with its npm.
    "crouton-alpha-free",
)


@pytest.mark.parametrize("model_id", _OPENCODE_RESPONSES)
def test_opencode_rows_on_openais_package_ride_the_responses_api(model_id: str) -> None:
    """Review round 1. models.dev's per-model ``provider.npm`` is
    ``@ai-sdk/openai`` for these nine, and on opencode every shipped
    ``@ai-sdk/openai`` row is ``openai-responses`` (74 of the 75 shipped rows
    follow ``npm``); pi.dev agrees for the seven it lists. They had inherited
    ``openai-completions``. Unmeasured: no opencode key."""

    row = _row("opencode", model_id)
    assert row.api == "openai-responses"
    assert row.base_url == "https://opencode.ai/zen/v1"


@pytest.mark.parametrize(
    ("provider", "model_id"),
    [
        ("google", "gemini-pro-latest"),
        ("google", "gemini-4-argon"),
        ("google-vertex", "gemini-4-argon"),
        ("opencode", "gemini-4-argon"),
        # The 2026-11-25 fold-back: OpenRouter marks all three reasoning
        # mandatory and pi.dev hides off and minimal on each; they take
        # gemini-4-argon's hand map.
        *(
            (provider, model_id)
            for provider in ("google", "google-vertex", "opencode")
            for model_id in ("gemini-4-carbon", "gemini-4-hydrogen", "gemini-4-neon")
        ),
    ],
)
def test_gemini_rows_that_cannot_switch_thinking_off_do_not_offer_it(provider: str, model_id: str) -> None:
    """Review round 1. With ``off`` offered, the Google adapters send
    ``thinkingBudget: 0`` for a launch with no level. models.dev lists effort
    low/medium/high with no toggle, pi.dev hides ``off`` and ``minimal``, and
    ``gemini-pro-latest``'s canonical row ``gemini-3.1-pro-preview`` carries
    the shipped hand map that hides both. Unmeasured: no Google key."""

    levels = get_supported_thinking_levels(_row(provider, model_id))
    assert "off" not in levels and "minimal" not in levels, levels


# === the fold-back of 2026-12-13, before 0.1.2 ===============================


def test_opencode_qwen3_8_omni_flash_rides_chat_completions() -> None:
    """It inherited the ``qwen`` family's ``anthropic-messages`` transport at
    ``https://opencode.ai/zen``. models.dev gives it no package of its own, so
    the provider's ``@ai-sdk/openai-compatible`` applies, which 66 of the 68
    shipped opencode rows without a package of their own follow; pi.dev's row is
    ``openai-completions``. It takes the transport 62 of opencode's 68 shipped
    ``openai-completions`` rows carry, and the map the generator derives on that
    wire from models.dev's ``[none, low, medium, xhigh]``, which is pi.dev's.
    Unmeasured: no opencode key."""

    row = _row("opencode", "qwen3.8-omni-flash")
    assert row.api == "openai-completions"
    assert row.base_url == "https://opencode.ai/zen/v1"
    assert row.compat is None and row.headers is None
    assert get_supported_thinking_levels(row) == ["off", "low", "medium", "xhigh"]
    assert (row.thinking_level_map or {})["off"] == "none"


def test_huggingface_inkling_2_small_does_not_send_none_for_off() -> None:
    """The fold-back's one ``!`` line. The shipped row sent off as
    ``reasoning_effort: "none"``; models.dev's huggingface row now lists effort
    ``[minimal, low, medium, high, max]`` without ``none``, and pi.dev's row
    hides ``off``. Hidden here too, so off sends no effort and a fitted off
    lands on ``minimal``, the lowest level that list names. ``Inkling-2-Mini``,
    whose list there keeps ``none``, keeps ``"off": "none"``. Unmeasured: no
    Hugging Face key."""

    row = _row("huggingface", "thinkingmachines/Inkling-2-Small")
    assert (row.thinking_level_map or {})["off"] is None
    assert get_supported_thinking_levels(row)[0] == "minimal"
    mini = _row("huggingface", "thinkingmachines/Inkling-2-Mini")
    assert (mini.thinking_level_map or {})["off"] == "none"


# === the fold-back of 2026-12-15, before 0.1.3 ===============================


@pytest.mark.parametrize("provider", ["minimax", "minimax-cn"])
def test_minimax_deepseek_flash_offers_deepseeks_tiers_adaptively(provider: str) -> None:
    """It took the provider's sole wire with MiniMax's ``forceAdaptiveThinking``
    and no map, so it offered ``off`` (sent as ``thinking: disabled``),
    ``minimal`` and ``medium`` and no ``max``. models.dev lists effort ``[low,
    high, max]``; pi.dev's rows carry the same flag with the map that names those
    three and hides ``off``. models.dev also lists a toggle; ``off`` stays hidden
    as on pi.dev and on every flagged MiniMax row, so it lands on ``low``.
    Unmeasured: no MiniMax key."""

    from aelix_ai.providers._anthropic_transforms import supports_adaptive_thinking

    row = _row(provider, "DeepSeek-Flash")
    assert supports_adaptive_thinking(row)
    assert get_supported_thinking_levels(row) == ["low", "high", "max"]
    assert (row.thinking_level_map or {})["off"] is None
