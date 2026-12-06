"""Parser edge cases: ``tools/parse.py`` is the data engine's front door.

These tests lock in the tricky parsing behavior a naive implementation gets
wrong (PLAN.md P3-2):

* ``parse_submission_block`` — key/value lines, continuation folds, bullet
  lists, bracketed lists, and prose-with-a-colon not being misread as a key;
* ``apply_aliases`` — non-standard field names -> canonical names;
* ``split_on_separator`` — multi-model posts split on ``----`` lines;
* ``extract_submissions_from_post`` — full + quick blocks, several per post;
* ``is_template_submission`` — unfilled templates detected and skipped;
* ``infer_vendor`` — hardware string -> vendor;
* ``normalize_tier`` — most-specific-first matching (no substring false
  positives such as bare ``16`` matching ``16-24``);
* ``split_backend`` — free-text backend -> (canonical enum value, leftover
  detail for notes): word-boundary matching, earliest-position-wins, with
  negation / gateway awareness (robustness FIX 3);
* ``resolve_backend`` — the engine-field rescue for platform-named backend
  fields ("HIP (ROCm)" + "engine: Strata" -> Strata);
* ``match_tag_key`` — exact curation-key matching with an underscore-boundary
  suffix (robustness FIX 9): "12" never matches inside "post_123_bob".

Every test is a pure function over string inputs — no network, no clock, no
filesystem — so the suite stays deterministic and CI-ready.
"""

import contextlib
import io
import unittest

from tests.util import load_json, load_tool


class TestParseSubmissionBlock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_simple_key_value(self):
        data = self.parse.parse_submission_block(
            "model_name: Swift-Qwen3.8-27B\nbackend: llama.cpp"
        )
        self.assertEqual(data["model_name"], "Swift-Qwen3.8-27B")
        self.assertEqual(data["backend"], "llama.cpp")

    def test_nonempty_value_folds_with_space(self):
        # A non-empty string value folds continuation lines in with a space.
        data = self.parse.parse_submission_block(
            "setup_notes: Cold start was slow\nPrefill took 41s on first run"
        )
        self.assertEqual(
            data["setup_notes"],
            "Cold start was slow Prefill took 41s on first run",
        )

    def test_empty_value_then_lines_become_comma_list(self):
        # An empty value followed by plain lines is collected as a list and
        # joined with ", ".
        data = self.parse.parse_submission_block(
            "hardware:\n2x AMD R9700\n128GB RAM"
        )
        self.assertEqual(data["hardware"], "2x AMD R9700, 128GB RAM")

    def test_bullet_list_joined(self):
        data = self.parse.parse_submission_block(
            "primary_use_case:\n* Agentic Coding\n* Roleplay"
        )
        self.assertEqual(data["primary_use_case"], "Agentic Coding, Roleplay")

    def test_inline_bracket_list_kept_verbatim(self):
        # A complete inline ``[a, b]`` is kept verbatim (preserves the
        # template markers for downstream detection).
        data = self.parse.parse_submission_block("tier: [≤16GB | 16-24GB]")
        self.assertEqual(data["tier"], "[≤16GB | 16-24GB]")

    def test_prose_with_colon_not_misread_as_key(self):
        # "Slow prefill: 41s TTFT" must fold into the prior value, not start a
        # new key — a key is a single identifier word followed directly by a
        # colon, so "Slow prefill" (with a space) never qualifies.
        data = self.parse.parse_submission_block(
            "setup_notes: Cold start was slow\nSlow prefill: 41s TTFT on first run"
        )
        self.assertNotIn("slow", data)
        self.assertIn("41s TTFT", data["setup_notes"])

    def test_empty_value_then_single_line(self):
        data = self.parse.parse_submission_block(
            "model_name:\nSwift-Qwen3.8-27B-Uncensored"
        )
        self.assertEqual(data["model_name"], "Swift-Qwen3.8-27B-Uncensored")


class TestApplyAliases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_alias_renamed_to_canonical(self):
        data = self.parse.apply_aliases({"power": "350W", "tps": "42"})
        self.assertEqual(data["power_draw"], "350W")
        self.assertEqual(data["throughput_tps"], "42")
        self.assertNotIn("power", data)
        self.assertNotIn("tps", data)

    def test_all_aliases_renamed(self):
        data = self.parse.apply_aliases(
            {
                "power": "350W",
                "cold_load_ttft": "41s",
                "context_length": "32k",
                "tps": "42",
            }
        )
        self.assertEqual(
            set(data),
            {"power_draw", "ttft_cold", "stable_context_tested", "throughput_tps"},
        )

    def test_canonical_wins_over_alias(self):
        # If both the alias and the canonical name are present, the alias is
        # dropped and the canonical value is preserved.
        data = self.parse.apply_aliases({"power": "300W", "power_draw": "350W"})
        self.assertEqual(data["power_draw"], "350W")
        self.assertNotIn("power", data)

    def test_friendly_template_aliases(self):
        # The forum promo template + the thread's Quick Submit use friendly
        # single-token names; they all map to the canonical fields.
        data = self.parse.apply_aliases(
            {
                "gpu": "1x RTX 4090 24GB",
                "vram": "24-32GB",
                "model": "Qwen3.8-27B",
                "quant": "GGUF Q4_K_M",
                "use_case": "daily chat",
                "notes": "fast cold load",
                "speed": "45 tok/s",
            }
        )
        self.assertEqual(
            data,
            {
                "hardware": "1x RTX 4090 24GB",
                "tier": "24-32GB",
                "model_name": "Qwen3.8-27B",
                "quant_package": "GGUF Q4_K_M",
                "primary_use_case": "daily chat",
                "setup_notes": "fast cold load",
                "throughput_tps": "45 tok/s",
            },
        )

    def test_speed_alias_variants(self):
        for alias in ("speed", "tok_s", "tokens_per_second", "tps"):
            with self.subTest(alias=alias):
                data = self.parse.apply_aliases({alias: "30 t/s"})
                self.assertEqual(data.get("throughput_tps"), "30 t/s")
                self.assertNotIn(alias, data)

    def test_friendly_alias_loses_to_canonical(self):
        # A post using both the friendly and canonical name keeps canonical.
        data = self.parse.apply_aliases(
            {"model": "OldName", "model_name": "NewName", "speed": "1 t/s",
             "throughput_tps": "45 t/s"}
        )
        self.assertEqual(data["model_name"], "NewName")
        self.assertEqual(data["throughput_tps"], "45 t/s")
        self.assertNotIn("model", data)
        self.assertNotIn("speed", data)


class TestSplitOnSeparator(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_no_separator_single_block(self):
        block = "model_name: A\nbackend: x"
        self.assertEqual(self.parse.split_on_separator(block), [block])

    def test_one_separator_two_blocks(self):
        block = "model_name: A\nbackend: x\n------\nmodel_name: B\nbackend: y"
        parts = self.parse.split_on_separator(block)
        self.assertEqual(len(parts), 2)
        self.assertIn("model_name: A", parts[0])
        self.assertIn("model_name: B", parts[1])

    def test_short_dashes_are_not_a_separator(self):
        # Fewer than 4 dashes is not a separator line.
        block = "model_name: A\n---\nbackend: x"
        self.assertEqual(len(self.parse.split_on_separator(block)), 1)

    def test_multiple_separators(self):
        block = "A\n------\nB\n------\nC"
        self.assertEqual(len(self.parse.split_on_separator(block)), 3)


class TestExtractSubmissionsFromPost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def _post(self, cooked):
        return {"cooked": cooked, "post_number": 5, "username": "tester", "id": 123}

    def test_full_submission_extracted(self):
        post = self._post(
            "[COMMUNITY-SUBMISSION]\n"
            "model_name: Qwen3.8-27B\n"
            "tier: ≤16GB\n"
            "[/COMMUNITY-SUBMISSION]"
        )
        subs = self.parse.extract_submissions_from_post(post)
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["type"], "full")
        self.assertEqual(subs[0]["data"]["model_name"], "Qwen3.8-27B")

    def test_quick_submit_extracted(self):
        post = self._post(
            "[QUICK-SUBMIT]\n"
            "model_name: DeepSeek-R1-8B\n"
            "backend: llama.cpp\n"
            "[/QUICK-SUBMIT]"
        )
        subs = self.parse.extract_submissions_from_post(post)
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["type"], "quick")
        self.assertEqual(subs[0]["data"]["model_name"], "DeepSeek-R1-8B")

    def test_multiple_blocks_in_one_post(self):
        post = self._post(
            "[COMMUNITY-SUBMISSION]\nmodel_name: A\n[/COMMUNITY-SUBMISSION]\n"
            "[QUICK-SUBMIT]\nmodel_name: B\n[/QUICK-SUBMIT]"
        )
        subs = self.parse.extract_submissions_from_post(post)
        self.assertEqual(len(subs), 2)

    def test_multi_model_separator_splits_into_two(self):
        # One post holding two models separated by a ``----`` line yields two
        # independent submissions.
        post = self._post(
            "[COMMUNITY-SUBMISSION]\n"
            "model_name: A\n"
            "------\n"
            "model_name: B\n"
            "[/COMMUNITY-SUBMISSION]"
        )
        subs = self.parse.extract_submissions_from_post(post)
        self.assertEqual(len(subs), 2)
        self.assertEqual(subs[0]["data"]["model_name"], "A")
        self.assertEqual(subs[1]["data"]["model_name"], "B")

    def test_post_without_blocks_is_empty(self):
        post = self._post("Just a normal forum post with no submissions.")
        self.assertEqual(self.parse.extract_submissions_from_post(post), [])


class TestIsTemplateSubmission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_unfilled_template_detected(self):
        # A value carrying a template marker is an unfilled template.
        data = {
            "tier": "[≤16GB | 16-24GB | ...]",
            "hardware": "my rig",
            "backend": "llama.cpp",
            "model_name": "SomeModel",
        }
        self.assertTrue(self.parse.is_template_submission(data))

    def test_all_core_fields_empty_detected(self):
        data = {
            "tier": "", "hardware": "", "backend": "", "model_name": "",
            "notes": "left blank",
        }
        self.assertTrue(self.parse.is_template_submission(data))

    def test_real_submission_not_template(self):
        data = {
            "tier": "≤16GB",
            "hardware": "RTX 4090 24GB",
            "backend": "llama.cpp",
            "model_name": "Qwen3.8-27B Q4_K_M",
        }
        self.assertFalse(self.parse.is_template_submission(data))

    def test_quick_submit_fill_in_phrases_are_placeholders(self):
        # The thread's Quick Submit template wraps fill-in instructions in
        # brackets. Once its friendly names alias to canonical fields, these
        # must still be detected as an unfilled template (not leak a fake
        # "Your GPU model + VRAM" submission into the dataset).
        for value in (
            "[Your GPU model + VRAM]",
            "[Model name + quant]",
            "[What you use it for]",
            "[One sentence: does it work? any quirks?]",
        ):
            with self.subTest(value=value):
                self.assertTrue(self.parse._looks_like_placeholder(value))

    def test_genuine_bracketed_values_are_not_placeholders(self):
        # Users wrap real values in brackets; none of them may trip the
        # fill-in-phrase detection.
        for value in (
            "[llama-cpp]",
            "[8192]",
            "[default]",
            "[1 tokens/sec]",
            "[192-256GB+]",
            "[RTX 5090 + IceLake Xeon]",
            "[DeepSeek-R1:671b-0528_q8_0]",
            "[ unsloth/DeepSeek-R1-GGUF-UD at main ]",
            "[translation of government journal from 481 BCE China]",
        ):
            with self.subTest(value=value):
                self.assertFalse(self.parse._looks_like_placeholder(value))

    def test_unfilled_quick_template_after_aliasing_is_skipped(self):
        # Full pipeline check: the unfilled Quick Submit template, with its
        # friendly names aliased, is recognized as a template.
        data = self.parse.apply_aliases(
            {
                "gpu": "[Your GPU model + VRAM]",
                "model": "[Model name + quant]",
                "use_case": "[What you use it for]",
                "verdict": "[One sentence: does it work? any quirks?]",
            }
        )
        self.assertTrue(self.parse.is_template_submission(data))


class TestPromoTemplateEndToEnd(unittest.TestCase):
    """The forum promo template (Post1/Post2) is the single source of truth
    for what we ask contributors. It must round-trip: every line parseable,
    every parsed field displayed on the site, and the unfilled form skipped."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    #: The exact template block both forum posts ship (identical).
    TEMPLATE = (
        "[COMMUNITY-SUBMISSION]\n"
        "hardware: [e.g., 1x RTX 4090 24GB + 128GB RAM]\n"
        "vram:     [e.g., 24GB — pick: under 16 / 16-23 / 24-31 / 32-47 / 48-95 / 96+ GB]\n"
        "model:    [e.g., Llama 3.1 8B, Qwen3.8-27B]\n"
        "backend:  [e.g., Ollama, llama.cpp, vLLM]\n"
        "quant:    [e.g., Q4_K_M, Q5_K_S, FP16, FP8]\n"
        "speed:    [e.g., 45 tok/s, ~30 t/s] (optional)\n"
        "use_case: [e.g., daily chat, coding, summarization]\n"
        "notes:    [e.g., launch flags, quirks, anything else] (optional)\n"
        "[/COMMUNITY-SUBMISSION]"
    )

    def _post(self, body):
        return {
            "cooked": "<p>" + body.replace("\n", "<br>") + "</p>",
            "post_number": 30,
            "username": "tester",
            "id": 999,
        }

    def test_filled_template_parses_all_fields(self):
        body = (
            "[COMMUNITY-SUBMISSION]\n"
            "hardware: 1x RTX 4090 24GB + 128GB RAM\n"
            "vram: 24-32GB\n"
            "model: Qwen3.8-27B\n"
            "backend: llama.cpp\n"
            "quant: GGUF Q4_K_M\n"
            "speed: 45 tok/s\n"
            "use_case: daily chat\n"
            "notes: fast cold load\n"
            "[/COMMUNITY-SUBMISSION]"
        )
        subs = self.parse.extract_submissions_from_post(self._post(body))
        self.assertEqual(len(subs), 1)
        self.assertFalse(self.parse.is_template_submission(subs[0]["data"]))
        data = subs[0]["data"]
        self.assertEqual(data["hardware"], "1x RTX 4090 24GB + 128GB RAM")
        self.assertEqual(data["tier"], "24-32GB")
        self.assertEqual(data["model_name"], "Qwen3.8-27B")
        self.assertEqual(data["backend"], "llama.cpp")
        self.assertEqual(data["quant_package"], "GGUF Q4_K_M")
        self.assertEqual(data["throughput_tps"], "45 tok/s")
        self.assertEqual(data["primary_use_case"], "daily chat")
        self.assertEqual(data["setup_notes"], "fast cold load")

    def test_unfilled_template_is_skipped(self):
        subs = self.parse.extract_submissions_from_post(self._post(self.TEMPLATE))
        self.assertEqual(len(subs), 1, "the block itself must be extracted")
        self.assertTrue(
            self.parse.is_template_submission(subs[0]["data"]),
            "the unfilled promo template must be detected as a template",
        )


class TestInferVendor(unittest.TestCase):
    """B5: vendor inference collects ALL GPU vendor signals — exactly one
    -> that vendor, two or more -> "Mixed", none -> "" (unknown). CPU names
    (Xeon, Ryzen, Threadripper, EPYC) are never GPU vendor signals."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_single_vendor_mapping(self):
        cases = {
            "NVIDIA RTX 4090": "NVIDIA",
            "RTX 5090 32GB": "NVIDIA",
            "4090": "NVIDIA",
            "2× 3090": "NVIDIA",
            "AMD R9700 32GB": "AMD",
            "R9700": "AMD",
            "2x Radeon RX 7900 XTX": "AMD",
            "Apple M3 Ultra Mac Studio": "Apple",
            "M3 Ultra": "Apple",
            "Intel Arc A770": "Intel",
        }
        for hardware, expected in cases.items():
            with self.subTest(hardware=hardware):
                self.assertEqual(self.parse.infer_vendor(hardware), expected)

    def test_multi_vendor_is_mixed(self):
        # A rig with GPUs from two vendors is neither "NVIDIA" nor "AMD".
        for hardware in ("4090 + R9700", "RTX 5090 + R9700",
                         "2x 4090 + 1x MI300"):
            with self.subTest(hardware=hardware):
                self.assertEqual(self.parse.infer_vendor(hardware), "Mixed")

    def test_cpu_names_are_not_gpu_vendors(self):
        # A CPU next to a single GPU never flips the rig to Mixed.
        for hardware in ("5090 + Xeon 1024GB",
                         "RTX 5090 + IceLake Xeon CPU (1024 GB)",
                         "1x RTX 4090 24GB, Ryzen 9 5900X, 128GB DDR4"):
            with self.subTest(hardware=hardware):
                self.assertEqual(self.parse.infer_vendor(hardware), "NVIDIA")

    def test_no_gpu_signal_is_unknown(self):
        self.assertEqual(self.parse.infer_vendor("some unknown box"), "")
        self.assertEqual(self.parse.infer_vendor("Ryzen 9 5900X + Threadripper"), "")
        self.assertEqual(self.parse.infer_vendor(""), "")

    def test_p3_vendor_keyword_gaps(self):
        # P3-19 (audit B13 / BUG-12): the keyword gaps the audit found —
        # GTX-era and Tesla NVIDIA cards, RX 5xxx / RX 1xxx (spaced and
        # glued), Intel Arc / Battlemage without the "Intel" prefix.
        cases = {
            "1x GTX 1080": "NVIDIA",
            "GTX 1660 Super": "NVIDIA",
            "Tesla T4 16GB": "NVIDIA",
            "RX 580 8GB": "AMD",
            "RX 5700 XT": "AMD",
            "rx6600": "AMD",          # glued form
            "1xRX 6800 XT": "AMD",    # count glued to the prefix
            "Arc A770 16GB": "Intel",
            "Battlemage graphics": "Intel",
        }
        for hardware, expected in cases.items():
            with self.subTest(hardware=hardware):
                self.assertEqual(self.parse.infer_vendor(hardware), expected)

    def test_arc_keyword_is_substring_safe(self):
        # "arc " carries a trailing space ON PURPOSE: a bare "arc" would
        # match "search" / "research" / "March" — prose that names no GPU
        # must stay vendor-less.
        for hardware in ("card for search and research",
                         "March 5th build", "a research box"):
            with self.subTest(hardware=hardware):
                self.assertEqual(self.parse.infer_vendor(hardware), "")


class TestNormalizeTier(unittest.TestCase):
    """A3: the schema's tiers are DISJOINT bands (v2.3) — t1 <16 <= t2 <24
    <= t3 <32 <= t4 <48 <= t5 <96 <= t6 — so every VRAM amount has exactly
    one home. Most-specific patterns first (a bare "16" never matches
    inside "16-23"); multi-GPU figures are summed; legacy range labels that
    straddle two bands are refined against the hardware description."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_new_disjoint_labels(self):
        cases = {
            "Under 16 GB": "t1",
            "16-23GB": "t2",
            "24-31GB": "t3",
            "32-47GB": "t4",
            "48-95GB": "t5",
            "96+ GB": "t6",
            "96GB": "t6",
        }
        for tier_str, expected in cases.items():
            with self.subTest(tier=tier_str):
                self.assertEqual(self.parse.normalize_tier(tier_str), expected)

    def test_single_numbers_map_to_their_band(self):
        # The 32GB gap is closed: a bare "32" (RTX 5090) is t4, not None.
        cases = {
            "8": "t1", "12": "t1",
            "16": "t2", "20": "t2",
            "24": "t3", "28": "t3",
            "32": "t4", "36": "t4", "40": "t4",
            "48": "t5", "64": "t5", "80": "t5",
            "96": "t6", "128": "t6", "196": "t6", "256": "t6",
        }
        for num, expected in cases.items():
            with self.subTest(num=num):
                self.assertEqual(self.parse.normalize_tier(num), expected)

    def test_multigpu_figures_are_summed(self):
        cases = {
            "4x24GB": "t6",     # 4×24 = 96
            "2 x 16 GB": "t4",  # 2×16 = 32
            "4x8GB": "t4",      # 4×8 = 32
            "2×32GB": "t5",     # 2×32 = 64
        }
        for tier_str, expected in cases.items():
            with self.subTest(tier=tier_str):
                self.assertEqual(self.parse.normalize_tier(tier_str), expected)

    def test_legacy_labels_wholly_inside_one_band(self):
        cases = {
            "48-64GB": "t5",
            "96-128GB": "t6",
            "128-196GB": "t6",
            "192-256GB+": "t6",
            "196-256GB": "t6",
            "256GB+": "t6",
        }
        for tier_str, expected in cases.items():
            with self.subTest(tier=tier_str):
                self.assertEqual(self.parse.normalize_tier(tier_str), expected)

    def test_straddling_legacy_labels_refine_from_hardware(self):
        p = self.parse.normalize_tier
        # A 16GB card that picked the old "≤16" label is t2 (16GB is t2).
        self.assertEqual(p("≤16GB", "Radeon VII 16GB HBM2"), "t2")
        # A 20GB card that picked the old "16-24" label is t2.
        self.assertEqual(p("16-24GB", "1x RTX-4000 Ada SFF (20 GB)"), "t2")
        # A 24GB card that picked the old "24-32" label is t3.
        self.assertEqual(p("24-32GB", "1x RTX 4090 24GB"), "t3")
        # 2 x 32GB picked the old "32-64" label -> 64GB total -> t5.
        self.assertEqual(
            p("32-64GB", "2 x R9700 32GB, Threadripper 3960X, 128GB DDR4"), "t5")
        # The count can trail the capacity: "24GB x4" = 96 -> t6.
        self.assertEqual(p("48-96GB", "Intel Arc B60 24GB x4"), "t6")
        # The "5900X" trap: a CPU model name ending in "x" must NOT be read
        # as a multi-GPU count times the system RAM.
        self.assertEqual(
            p("24-32GB", "1x RTX 4090 24GB, Ryzen 9 5900X, 128GB DDR4"), "t3")
        # The "4x32GB" RAM trap: "128GB DDR4 ... 4x32GB double-rank" is four
        # RAM modules, not four GPUs — the GPU's 24GB (the first "N GB"
        # figure) is the refinement, so the old "24-32" label stays t3.
        self.assertEqual(
            p("24-32GB",
              "1x RTX 4090 24GB, Ryzen 9 5900X, 128GB DDR4-3600 CL18 "
              "(2x CMK64GX4M2D3600C18, 4x32GB double-rank), Aorus X570"),
            "t3")

    def test_straddling_without_hardware_keeps_the_lower_band(self):
        # No explicit total in the hardware -> the conservative lower band
        # (never guess up).
        p = self.parse.normalize_tier
        self.assertEqual(p("≤16GB"), "t1")
        self.assertEqual(p("16-24GB"), "t2")
        self.assertEqual(p("24-32GB"), "t3")
        self.assertEqual(p("32-64GB"), "t4")
        self.assertEqual(p("48-96GB"), "t5")

    def test_en_dash_and_space_variants(self):
        self.assertEqual(self.parse.normalize_tier("196 GB – 256 GB+"), "t6")

    def test_canonical_tier_ids_pass_through(self):
        """Robustness FIX 1 (Phase 1A): the structured block's vram field
        carries the schema's own tier IDs — they are already normalized and
        must be returned verbatim. The bug: rule 4 read the digit out of
        "t4" as "4 GB" and mapped it to t1, mis-tiering the 6 live
        submissions whose raw data said t2-t5 (posts 55/56/57/59/70/76)."""
        p = self.parse.normalize_tier
        for tid in ("t1", "t2", "t3", "t4", "t5", "t6"):
            with self.subTest(tier=tid):
                self.assertEqual(p(tid), tid)
        # Case + surrounding-whitespace variants of the canonical IDs.
        self.assertEqual(p("T4"), "t4")
        self.assertEqual(p(" t2 "), "t2")
        # The guard must NOT fire on values that merely start with a
        # canonical ID + extra text: those fall through to the band rules.
        self.assertEqual(p("t2 (16-23GB)"), "t2")

    def test_non_gb_units_are_not_guessed(self):
        """Robustness FIX 1 (Phase 1A): a tier value carrying an explicit
        non-GB unit is not a GB figure — no band is derivable, so None
        (Unclassified). The bug: "10TB" fell through to the single-number
        rule as "10" -> t1 and "512MB" as "512" -> t6. parse.py's
        "tier not normalizable" warning + validate.py's data-gap note flag
        the value instead of a silently wrong tier."""
        p = self.parse.normalize_tier
        self.assertIsNone(p("10TB"))
        self.assertIsNone(p("512MB"))
        self.assertIsNone(p("1.5 TB"))
        self.assertIsNone(p("2 TiB"))
        self.assertIsNone(p("10tb"))
        # GB figures (the unit the bands are defined in) still map.
        self.assertEqual(p("24GB"), "t3")
        self.assertEqual(p("24 GB"), "t3")
        self.assertEqual(p("24"), "t3")
        # GiB is ~1:1 with GB — same band either way, deliberately not
        # guarded (1 GiB of VRAM is a 24-31 GB card, not a unit error).
        self.assertEqual(p("24GiB"), "t3")

    def test_empty_and_unknown_return_none(self):
        self.assertIsNone(self.parse.normalize_tier(""))
        self.assertIsNone(self.parse.normalize_tier("some gibberish"))


class TestPlaceholderDetection(unittest.TestCase):
    """Unfilled template values — bracketed OR bare (the parser unbrackets
    before display) — are detected as placeholders, so they get blanked in
    every field. Genuine values, including prose that merely contains
    template-like words, are NOT placeholders (data-loss guard)."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_burhan_template_strings_are_placeholders(self):
        # The exact values that leaked onto the live site (P0-1): after
        # _unbracket() they are bare instruction strings, and they must be
        # caught with or without the user's bracket styling.
        for value in (
            "Prefill tok/s (if measured)",
            "[Prefill tok/s (if measured)]",
            "Seconds for first token after cold load",
            "[Seconds for first token after cold load]",
            "Launch flags, rope/yarn config, host RAM offload, prompt prefill behavior, quirks",
            "[Launch flags, rope/yarn config, host RAM offload, prompt prefill behavior, quirks]",
        ):
            with self.subTest(value=value):
                self.assertTrue(self.parse.is_placeholder(value))

    def test_instruction_phrases_are_placeholders(self):
        for value in (
            "pick: A or B",
            "[pick: A or B]",
            "Fill in your setup",
            "Your GPU model + VRAM",
            "Insert the model name",
            "Name here",
            "One sentence: does it work? any quirks?",
            "What you use it for",
            "Model name + quant",
            "Full model name + quant",
            "Example model name",
            "e.g., 45 tok/s, ~30 t/s",
        ):
            with self.subTest(value=value):
                self.assertTrue(self.parse.is_placeholder(value))

    def test_bracketed_option_list_is_a_placeholder(self):
        for value in (
            "[≤16GB | 16-24GB | 24-32GB]",
            "[vLLM | llama.cpp | Ollama]",
        ):
            with self.subTest(value=value):
                self.assertTrue(self.parse.is_placeholder(value))

    def test_genuine_values_are_not_placeholders(self):
        # Data-loss guard: real values from the live dataset — several
        # contain template-like words mid-prose and must survive.
        for value in (
            "MoE A3B — fits 12.7GB incl. KV headroom. verify quality for your task, "
            "but pipeline ran coherent through 65k. | llama.cpp subprocess, ROCm/ROCm backends",
            "launch flags: --ctx-size 8192 --flash-attn on",
            "Tuned launch flags, got 20% more throughput",
            "41 seconds for the first token",
            "Linux/ROCm",
            "amdgpu",
            "Windows 11 Pro + WSL2/Ubuntu 24.04 (96 GB allocated via .wslconfig)",
            "54.4 tps decode / 215 tok/s prefill (short ctx)",
            "120t/s code, 70t/s chat",
            "99-128 decode (median 108, on 50k+ token prompts)",
            "200t/s+ decode average",
            "llama.cpp vulkan with no performance tuning",
            "peak under load not measured",
        ):
            with self.subTest(value=value[:40]):
                self.assertFalse(self.parse.is_placeholder(value))

    def test_genuine_bracketed_values_are_not_placeholders(self):
        # Users wrap real values in brackets; none may trip detection.
        for value in (
            "[llama-cpp]",
            "[8192]",
            "[default]",
            "[1 tokens/sec]",
            "[192-256GB+]",
            "[RTX 5090 + IceLake Xeon]",
            "[DeepSeek-R1:671b-0528_q8_0]",
            "[ unsloth/DeepSeek-R1-GGUF-UD at main ]",
            "[translation of government journal from 481 BCE China]",
        ):
            with self.subTest(value=value):
                self.assertFalse(self.parse.is_placeholder(value))
                self.assertFalse(self.parse._looks_like_placeholder(value))

    def test_genuine_prose_starting_with_template_words(self):
        # P3-19 (audit B7 / BUG-9): genuine report prose that HAPPENS to
        # start with a template word is a real value, never blanked — the
        # instructional phrases are narrowed to the template's own forms
        # (test_instruction_phrases_are_placeholders still blanks them).
        for value in (
            "Your results may vary",
            "Model name is X",
            "Example: runs fine",
            "One sentence: it works",
            "Your mileage will vary with quant choice",
            "Example throughput: 45 tok/s",
        ):
            with self.subTest(value=value):
                self.assertFalse(self.parse.is_placeholder(value), value)
        # The template forms still blank (the P0-1 lesson holds).
        for value in ("Your GPU model + VRAM", "Model name + quant",
                      "Example model name",
                      "One sentence: does it work? any quirks?"):
            with self.subTest(value=value):
                self.assertTrue(self.parse.is_placeholder(value), value)


class TestSpeedSplit(unittest.TestCase):
    """A speed string carrying both a prefill and a decode figure is split
    so the (much faster) prompt-processing number never lands in decode_tps
    and corrupts the "fastest setups" ranking (P0-2)."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_pp_tg_split(self):
        # The exact live case: post 33 (manoreken2).
        self.assertEqual(
            self.parse.split_speed("PP 120t/s, TG 2.5 t/s", ""),
            ("120", "2.5"),
        )

    def test_glued_pp_tg_shorthand(self):
        # P3-19 (audit B8 / BUG-10): the glued llama.cpp-bench shorthand —
        # no whitespace before the labels, so both the label-first and the
        # label-trailing patterns miss and the WHOLE string used to become
        # the decode (the prefill figure corrupting the ranking).
        for value, expected in (
            ("120pp/25tg", ("120", "25")),
            ("120pp 25tg", ("120", "25")),
            ("120pp, 25tg", ("120", "25")),
            ("3,000pp/25tg", ("3000", "25")),
            ("~120.5pp/25.5tg", ("120.5", "25.5")),
        ):
            with self.subTest(value=value):
                self.assertEqual(self.parse.split_speed(value, ""), expected)
        # The spaced forms keep working (the glued pattern is additive).
        self.assertEqual(self.parse.split_speed("120 pp / 25 tg", ""),
                         ("120", "25"))
        self.assertEqual(
            self.parse.split_speed("~170 tok/s tg / ~3,000 pp at 4K", ""),
            ("3000", "170"))

    def test_pp_tg_variants(self):
        for value in (
            "PP 120 t/s, TG 2.5 t/s",
            "pp 120 t/s; tg 2.5 t/s",
            "PP: 120, TG: 2.5",
            "TG 2.5 t/s, PP 120 t/s",
        ):
            with self.subTest(value=value):
                self.assertEqual(self.parse.split_speed(value, ""), ("120", "2.5"))

    def test_label_first_split(self):
        self.assertEqual(self.parse.split_speed("prefill: 120, decode: 2.5", ""),
                         ("120", "2.5"))
        self.assertEqual(self.parse.split_speed("decode: 2.5, prefill: 120", ""),
                         ("120", "2.5"))

    def test_label_trailing_split(self):
        self.assertEqual(self.parse.split_speed("120 t/s prefill, 2.5 t/s decode", ""),
                         ("120", "2.5"))
        # The s1ugh34d live shape (decode first, unit variants, trailing note).
        self.assertEqual(
            self.parse.split_speed("54.4 tps decode / 215 tok/s prefill (short ctx)", ""),
            ("215", "54.4"),
        )
        # "200t/s+ decode average" + a separately reported prefill field.
        self.assertEqual(self.parse.split_speed("200t/s+ decode average",
                                               "5200-6200t/s"),
                         ("5200-6200t/s", "200"))
        # Kif's live shape: a range with the label trailing the last figure.
        self.assertEqual(
            self.parse.split_speed("99-128 decode (median 108, on 50k+ token prompts)",
                                   "825-3600 on uncached tokens"),
            ("825-3600 on uncached tokens", "128"),
        )

    def test_single_unlabeled_value_is_decode(self):
        # No PP/TG distinction -> historic behavior: the whole string is the
        # decode figure and any separately reported prefill is preserved.
        self.assertEqual(self.parse.split_speed("30 t/s", ""), ("", "30 t/s"))
        self.assertEqual(self.parse.split_speed("~20-30 t/s", ""), ("", "~20-30 t/s"))
        # Wave 1A override: "code"/"chat" ARE workload-context decode labels
        # (the f41n/post-5 shape), so this string now decomposes — the first
        # context figure (code, 120) fills decode_tps and the verbatim string
        # is preserved in the notes via speed_context_note.
        self.assertEqual(self.parse.split_speed("120t/s code, 70t/s chat", ""),
                         ("", "120"))
        self.assertEqual(self.parse.split_speed("68-92", "1200@0ctx"),
                         ("1200@0ctx", "68-92"))

    def test_lone_labeled_figure_fills_only_its_slot(self):
        # A lone prefill figure is NOT a decode measurement (and vice versa).
        self.assertEqual(self.parse.split_speed("PP 120 t/s", ""), ("120", ""))
        self.assertEqual(self.parse.split_speed("TG 2.5 t/s", ""), ("", "2.5"))
        self.assertEqual(self.parse.split_speed("prefill: 120", ""), ("120", ""))

    def test_empty_and_placeholder_input(self):
        self.assertEqual(self.parse.split_speed("", "120"), ("120", ""))
        self.assertEqual(self.parse.split_speed("[Prefill tok/s (if measured)]", ""),
                         ("", ""))


class TestSpeedLabelDecomposition(unittest.TestCase):
    """Wave 1A: label-aware speed decomposition. The audit found 18/66
    submissions carrying multi-value speed strings ("131 t/s generation,
    2762 t/s prompt") whose second figure was lost — the Speed column
    rendered the raw string and the decode ranking saw a corrupt value.
    Every live shape in the dataset must now split."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_generation_prompt_labels(self):
        # The f41n shape (posts 42/47): "N t/s generation, M t/s prompt".
        self.assertEqual(
            self.parse.split_speed("131 t/s generation, 2762 t/s prompt", ""),
            ("2762", "131"))
        self.assertEqual(
            self.parse.split_speed("84 t/s generation, 1722 t/s prompt", ""),
            ("1722", "84"))
        # Generation-only: decode fills, prefill stays empty.
        self.assertEqual(self.parse.split_speed("51 t/s generation", ""),
                         ("", "51"))
        self.assertEqual(self.parse.split_speed("240 t/s generation", ""),
                         ("", "240"))

    def test_generation_with_parenthetical_variants(self):
        # Post 42's warm/cold variants: the FIRST generation figure is the
        # decode, the FIRST prompt figure the prefill; later cold-start
        # figures stay in the verbatim string (raw block / forum post).
        self.assertEqual(
            self.parse.split_speed(
                "12 t/s generation (warm), 12 t/s prompt, "
                "5 t/s first cold prompt", ""),
            ("12", "12"))
        self.assertEqual(
            self.parse.split_speed(
                "17 t/s generation (warm, 15.5-18), 14 t/s prompt, "
                "10 t/s first cold prompt", ""),
            ("14", "17"))

    def test_bare_pp_tg_thousands(self):
        # Task shapes: bare multi-digit pp ("3000 pp") AND the Phase-1
        # comma-thousands form ("3,000 pp") — both strip to a plain number.
        self.assertEqual(
            self.parse.split_speed("170 tok/s tg / 3000 pp at 4K", ""),
            ("3000", "170"))
        self.assertEqual(
            self.parse.split_speed("~170 tok/s tg / ~3,000 pp at 4K", ""),
            ("3000", "170"))

    def test_code_chat_context_labels(self):
        # Workload-context decode figures: the first context figure fills
        # decode_tps (post 5: code 120, chat 70 -> 120).
        self.assertEqual(self.parse.split_speed("120t/s code, 70t/s chat", ""),
                         ("", "120"))
        self.assertEqual(self.parse.split_speed("~50t/s chat", ""), ("", "50"))
        self.assertEqual(self.parse.split_speed("120 t/s coding, 70 t/s chat", ""),
                         ("", "120"))
        # Label-first context forms.
        self.assertEqual(self.parse.split_speed("code: 120, chat: 70", ""),
                         ("", "120"))

    def test_context_labels_never_fire_on_prose(self):
        # Post 54's "synthetic code generation" range and post 62's "Claude
        # Code lanes" are prose mentions — no figure is adjacent to the
        # label, so the whole string stays the decode figure.
        for value in (
            "~110-142 tok/s measured on synthetic code generation "
            "through 64K context, not a general workload average",
            "65.5 tok/s weighted-avg decode in live agent use (10 requests, "
            "65-100k ctx, range 55-74); multi-agent fan-out (2-3 concurrent "
            "Claude Code lanes): 41-45 tok/s weighted per lane",
        ):
            with self.subTest(value=value[:40]):
                self.assertEqual(self.parse.split_speed(value, ""),
                                 ("", value))

    def test_prefill_eval_labels(self):
        # Post 46's mattlach shape: "Pre-fill: ~2,200 tok/s. Eval ~75-80".
        self.assertEqual(
            self.parse.split_speed("Pre-fill: ~2,200 tok/s. Eval ~75-80 tok/s", ""),
            ("2200", "75"))
        self.assertEqual(
            self.parse.split_speed("Pre-fill 60-62 tok/s. Evaluation 12-14 tok/s", ""),
            ("60", "12"))

    def test_prompt_processing_parenthetical(self):
        # Post 61: the labeled figure is the prefill; the remaining
        # UNIT-bearing figure ("11 tok/s") is the decode — the historic
        # "single unlabeled figure is decode" rule, unit-guarded.
        self.assertEqual(
            self.parse.split_speed("11 tok/s (32 tok/s prompt processing)", ""),
            ("32", "11"))

    def test_prompt_read_and_plus_prefill(self):
        # Post 75's "prompt read ~2,550 tok/s" (leading phrase label) and
        # post 68's "430+ tok/s prefill" (the "+" between figure and unit).
        self.assertEqual(
            self.parse.split_speed(
                "~94 tok/s decode (82–100 by prompt, MTP drafting); "
                "prompt read ~2,550 tok/s at 32K, ~3,080 tok/s at 110K", ""),
            ("2550", "94"))
        self.assertEqual(
            self.parse.split_speed(
                "~30-65 tok/s decode, ~290-430+ tok/s prefill, "
                "dependent on task", ""),
            ("430", "65"))

    def test_existing_prefill_still_preserved_without_labels(self):
        # The no-label path is untouched: separately reported prefill fields
        # survive verbatim.
        self.assertEqual(self.parse.split_speed("60 tok/s", "1160 tok/s"),
                         ("1160 tok/s", "60 tok/s"))

    def test_speed_context_note(self):
        # The workload nuance survives client-side only via the notes: the
        # note fires for label-adjacent context figures, never for prose.
        note = self.parse.speed_context_note("120t/s code, 70t/s chat")
        self.assertEqual(note, "speed detail: 120t/s code, 70t/s chat")
        self.assertEqual(self.parse.speed_context_note("~50t/s chat"),
                         "speed detail: ~50t/s chat")
        self.assertEqual(
            self.parse.speed_context_note(
                "~110-142 tok/s measured on synthetic code generation "
                "through 64K context"),
            "")
        self.assertEqual(
            self.parse.speed_context_note(
                "65.5 tok/s weighted-avg decode (2-3 concurrent Claude Code "
                "lanes): 41-45 tok/s"),
            "")
        # Generation/prompt strings carry no workload context — no note.
        self.assertEqual(
            self.parse.speed_context_note("131 t/s generation, 2762 t/s prompt"),
            "")
        self.assertEqual(self.parse.speed_context_note(""), "")


class TestEngineModeInference(unittest.TestCase):
    """Wave 1A Enhancement B: 55/66 submissions left engine_mode empty;
    several carry unambiguous mode context in their OWN text. Inference is
    conservative by design — a signal must be stated, never inferred from a
    bare GPU mention or a component-level drive listing, and anything
    ambiguous stays empty (validate.py's data-gap note flags the empties)."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def infer(self, hardware, notes, backend=""):
        return self.parse.infer_engine_mode(hardware, notes, backend)

    def test_unified_memory_is_hybrid(self):
        self.assertEqual(
            self.infer("MacBook Pro M4 Max, 128 GB unified memory, "
                       "soldered NVMe", "Runs large-context agents"),
            "Hybrid (VRAM+RAM)")

    def test_apple_silicon_without_the_word_unified(self):
        # M-series chip + "on the Mac": unified memory is a hardware fact
        # of Apple Silicon, not a user claim (post 76's shape).
        self.assertEqual(
            self.infer("M5 Pro 15c CPU/16c GPU",
                       "Splash engine 1.7.2 ... on the Mac", "Other"),
            "Hybrid (VRAM+RAM)")

    def test_macos_mention_alone_is_not_hardware(self):
        # "macOS" is a platform mention — \bmac\b cannot match inside it,
        # and no Apple-Silicon hardware marker is present.
        self.assertEqual(self.infer("2x RTX 5060 Ti 16GB",
                                    "built on macOS, runs local models"),
                         "")

    def test_bare_mac_token_in_notes_is_not_apple_hardware(self):
        # P3-19 (audit B5): post 75's shape — an NVIDIA rig whose notes
        # mention "four older Mac models" (Mac *LLMs*). The bare \bmac\b
        # token in free-text prose no longer infers a mode; the rig's
        # genuine pinned-RAM signal still does (the value was always
        # Hybrid — the REASON was wrong).
        self.assertEqual(
            self.infer("2x RTX 5060 Ti 16GB + 96GB DDR5-6000",
                       "tested against four older Mac models, they failed; "
                       "71.7 GiB of experts in pinned RAM runs fine"),
            "Hybrid (VRAM+RAM)")
        # With no genuine signal, the Mac mention alone infers NOTHING.
        self.assertEqual(
            self.infer("2x RTX 5060 Ti 16GB",
                       "tested against four older Mac models, they failed"),
            "")

    def test_bare_m_digits_in_notes_are_not_chips(self):
        # "MiniMax M2" is a model NAME; a bare M\d in notes is not an
        # Apple-Silicon chip.
        self.assertEqual(
            self.infer("2x RTX 4090", "running MiniMax M2 the new model"),
            "")
        # The suffixed form IS a chip — in notes too.
        self.assertEqual(self.infer("", "runs great on my M4 Max"),
                         "Hybrid (VRAM+RAM)")

    def test_apple_hardware_field_still_matches(self):
        # The hardware/backend scan keeps the full marker set (a hardware
        # listing names hardware; the bare tokens belong there).
        self.assertEqual(
            self.infer("MacBook Pro M4 Max, 128 GB unified memory", ""),
            "Hybrid (VRAM+RAM)")
        self.assertEqual(self.infer("Mac Studio M4 Max", ""),
                         "Hybrid (VRAM+RAM)")

    def test_ssd_serving_tier_is_plus_ssd(self):
        # Post 26's shape: experts in VRAM, rest in RAM, lookup table on
        # NVMe — three tiers.
        self.assertEqual(
            self.infer("1x RTX 4090 24GB, Samsung 990 Pro NVMe (PCIe 4.0)",
                       "125B MoE hybrid: 6892 experts in VRAM, rest in RAM, "
                       "lookup table on NVMe", "Strata"),
            "Hybrid (VRAM+RAM+SSD)")
        self.assertEqual(
            self.infer("2x R9700 32GB",
                       "experts host-backed in RAM; PLE table served "
                       "from SSD", "vLLM"),
            "Hybrid (VRAM+RAM+SSD)")

    def test_hardware_drive_listing_is_not_a_serving_tier(self):
        # An installed NVMe drive named in the hardware field, with no
        # serving language anywhere, is not an SSD tier (posts 26/37's
        # hardware lists "Samsung 990 Pro NVMe" as a component).
        self.assertEqual(
            self.infer("1x RTX 4090 24GB, Samsung 990 Pro NVMe",
                       "chat profile, 1 slot, zero OOM across the log"),
            "")

    def test_no_disk_tier_negation_suppresses_ssd(self):
        # Post 28: "Everything running in VRAM and system RAM, no disk
        # tier" — the negation keeps it at the two-tier hybrid.
        self.assertEqual(
            self.infer("2 x R9700 32GB, Threadripper 3960X, 128GB DDR4",
                       "Everything running in VRAM and system RAM, "
                       "no disk tier", "Radiance"),
            "Hybrid (VRAM+RAM)")

    def test_cpu_only_declarations(self):
        # Post 46's Epyc rig: "(no GPU)" + "run better on the CPU".
        self.assertEqual(
            self.infer("AMD Epyc 7543 (Milan, 32C/64T), LXC container "
                       "with 128GB of RAM (no GPU)",
                       "Needed to tweak some settings to make the model "
                       "run better on the CPU", "Ollama"),
            "CPU-only")
        # Post 18 states the mode verbatim.
        self.assertEqual(
            self.infer("", "deepseek-v4.1-flash-colibri CPU-only inference "
                       "using colibri", "Colibri"),
            "CPU-only")

    def test_pinned_ram_is_hybrid(self):
        # Post 75's shape: "all 71.7 GiB of experts in pinned RAM".
        self.assertEqual(
            self.infer("2x RTX 5060 Ti 16GB + 96GB DDR5-6000",
                       "all 71.7 GiB of experts in pinned RAM", "Strata"),
            "Hybrid (VRAM+RAM)")

    def test_hybrid_word_is_hybrid(self):
        # Post 36: "figured this belongs in the hybrid bucket".
        self.assertEqual(
            self.infer("1x RTX 5080 16GB + 64GB DDR5-6400",
                       "Running Flash-Next on a 16GB card with Strata, "
                       "figured this belongs in the hybrid bucket",
                       "Strata"),
            "Hybrid (VRAM+RAM)")

    def test_spilled_parameters_are_hybrid(self):
        # Post 12_0: "Model parameters are spilled out to main memory
        # (1024GB)" — explicit RAM offload, even though the GPU mention
        # alone would say nothing.
        self.assertEqual(
            self.infer("RTX 5090 + IceLake Xeon",
                       "Model parameters are spilled out to main memory "
                       "(1024GB).", "llama.cpp"),
            "Hybrid (VRAM+RAM)")

    def test_vram_residency_is_vram_only(self):
        for hw, notes in (
            # Post 42_0: "all layers on GPU".
            ("1x RX 6800 XT 16GB + Ryzen 7 7700X",
             "llama-bench pp512 / tg128, 3 reps, all layers on GPU"),
            # Post 42_1: "-ngl 99" = all layers to the GPU.
            ("1x RX 6800 XT 16GB", "notes: -ngl 99 -fa 1 -ctk q8_0"),
            # Post 8_1: "VRAM footprint".
            ("Radeon VII 16GB HBM2 (gfx906)", "~5GB VRAM footprint"),
            # Post 8_2: "weight residency".
            ("Radeon VII 16GB HBM2 (gfx906)",
             "13.8GB VRAM = nearly full weight residency on 16GB"),
            # Post 8_4: "everything fits".
            ("Radeon VII 16GB HBM2 (gfx906)",
             "Fastest model tested; everything fits with massive KV "
             "headroom"),
            # Post 8_0: "fits 12.7GB" — the figure carries a decimal point
            # and an unbroken digit-to-unit edge ("12.7GB").
            ("Radeon VII 16GB HBM2 (gfx906), 32-core EPYC host, 67GB RAM",
             "MoE A3B — fits 12.7GB incl. KV headroom"),
        ):
            with self.subTest(notes=notes[:40]):
                self.assertEqual(self.infer(hw, notes), "VRAM-only")

    def test_bare_memory_specs_are_not_offload_claims(self):
        # "128Gb ram" / "67GB RAM" are capacity listings, not residency
        # statements — the figure must sit in an in/into/pinned/host
        # construction to count.
        self.assertEqual(
            self.infer("2 x w7900 + 128Gb ram",
                       "used with the Qwen chat templates"),
            "")
        self.assertEqual(
            self.infer("Radeon VII 16GB HBM2, 32-core EPYC host, 67GB RAM",
                       "Thinking model — emits reasoning_content"),
            "")

    def test_system_memory_requirement_is_not_offload(self):
        # Post 22: "~50GB of system memory required" — a requirement note,
        # not a residency claim ("system RAM" is the offload term).
        self.assertEqual(
            self.infer("4x AMD v620",
                       "~50GB of system memory required for it. Total KV "
                       "capacity ~840k tokens", "vLLM"),
            "")

    def test_ambiguous_stays_empty(self):
        # A 671B-class model on a 32 GB card with a SILENT notes field is
        # doubt, not a signal (posts 12_1-17's shapes).
        self.assertEqual(
            self.infer("RTX 5090 + IceLake Xeon",
                       "llama-server -m C:/work/hf/DeepSeek-R1.gguf "
                       "-c 8192 -t 10 --parallel 1", "llama.cpp"),
            "")
        # The Steam Deck APU: "VRAM limbo" is the contributor's own doubt.
        self.assertEqual(
            self.infer("The original Steam Deck LCD 4GB VRAM , 16GB RAM in "
                       "total (i.e. 4GB/12GB split)",
                       "Am I doing VRAM limbo with this?", "Koboldcpp"),
            "")
        # Post 37's agentic profile: "all-VRAM" describes the ALTERNATIVE
        # config in a comparison — not this entry's mode.
        self.assertEqual(
            self.infer("1x RTX 4090 24GB, Samsung 990 Pro NVMe",
                       "6343 expert slots / 12.0 GB VRAM thanks to KV "
                       "streaming (vs 1786 slots int8 all-VRAM)", "Strata"),
            "")
        # "Engine-picked placement" (posts 75_2/3) states no tier.
        self.assertEqual(
            self.infer("2x RTX 5060 Ti 16GB + 96GB DDR5-6000",
                       "Engine-picked placement, int8 KV, 512K context "
                       "(YaRN x2), no lossy flags", "Basalt"),
            "")

    def test_empty_input(self):
        self.assertEqual(self.infer("", "", ""), "")
        self.assertEqual(self.infer(None, None, None), "")


class TestEngineModeNegations(unittest.TestCase):
    """P3-17 (audit B4 / original BUG-7): the negation guards in BOTH
    normalizers. "not hybrid, VRAM only" and "VRAM-only (no RAM offload)"
    used to map to the hybrid because the bare tokens matched without
    reading the sentence; "RAM only" / "system RAM" fell through to the
    VRAM-only default. The guard: a negation cue (not / no / without /
    never / minus / nor) inside the CLAUSE window before a mode token
    suppresses it (the window is cut at the last .,;!? boundary, so a cue
    in an earlier clause never bleeds into this one); a RAM-EXCLUSIVE
    claim with no GPU becomes CPU-only; an SSD-only hierarchy claim stays
    "" (the honest unknown) instead of defaulting to VRAM-only."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def norm(self, value):
        return self.parse.normalize_engine_mode(value)

    # --- normalize_engine_mode: the BUG-7 case list ----------------------
    def test_negated_hybrid_is_not_hybrid(self):
        self.assertEqual(self.norm("not hybrid, VRAM only"), "VRAM-only")
        self.assertEqual(self.norm("not hybrid"), "VRAM-only")
        self.assertEqual(self.norm("without hybrid"), "VRAM-only")
        self.assertEqual(self.norm("never hybrid"), "VRAM-only")

    def test_negated_ram_offload_is_not_hybrid(self):
        self.assertEqual(self.norm("VRAM-only (no RAM offload)"), "VRAM-only")
        self.assertEqual(self.norm("no RAM offload"), "VRAM-only")

    def test_ram_exclusive_is_cpu_only(self):
        self.assertEqual(self.norm("RAM only"), "CPU-only")
        self.assertEqual(self.norm("system RAM only (no GPU)"), "CPU-only")
        self.assertEqual(self.norm("system RAM"), "CPU-only")
        self.assertEqual(self.norm("only RAM"), "CPU-only")
        self.assertEqual(self.norm("ram-only"), "CPU-only")

    def test_ssd_only_claim_stays_empty(self):
        # "offload to SSD" states a hierarchy tier, not a mode — the
        # honest unknown beats the old VRAM-only default.
        self.assertEqual(self.norm("offload to SSD"), "")
        self.assertEqual(self.norm("SSD"), "")

    def test_clause_boundary_stops_the_cue(self):
        # A cue in an EARLIER clause never bleeds into this one.
        self.assertEqual(
            self.norm("VRAM, no bottleneck, RAM offload"),
            "Hybrid (VRAM+RAM)")

    def test_positive_controls_unchanged(self):
        self.assertEqual(self.norm("hybrid (VRAM+RAM)"), "Hybrid (VRAM+RAM)")
        self.assertEqual(self.norm("VRAM-only"), "VRAM-only")
        self.assertEqual(self.norm("24GB VRAM + 64GB RAM offload"),
                         "Hybrid (VRAM+RAM)")
        self.assertEqual(self.norm("Unified memory — 73.4 GiB experts"),
                         "Hybrid (VRAM+RAM)")
        self.assertEqual(self.norm("CPU+GPU"), "CPU+GPU")
        self.assertEqual(self.norm("CPU only"), "CPU-only")
        self.assertEqual(self.norm("VRAM + RAM + SSD"), "Hybrid (VRAM+RAM+SSD)")
        # A bare "RAM offload" (no exclusive claim, no negation) keeps
        # the documented fallback — the guard changes negations, never
        # positive claims.
        self.assertEqual(self.norm("RAM offload"), "VRAM-only")
        self.assertEqual(self.norm(""), "")

    # --- infer_engine_mode: the same guard --------------------------------
    def test_infer_negation_guards(self):
        infer = self.parse.infer_engine_mode
        self.assertEqual(infer("2x RTX 4090", "not hybrid, VRAM only"), "")
        self.assertEqual(infer("2x RTX 4090", "VRAM-only (no RAM offload)"), "")
        self.assertEqual(infer("2x RTX 4090",
                               "no RAM offload, everything on GPU"), "")

    def test_infer_positive_offload_still_fires(self):
        infer = self.parse.infer_engine_mode
        self.assertEqual(
            infer("rig", "71.7 GiB of experts in pinned RAM"),
            "Hybrid (VRAM+RAM)")
        self.assertEqual(infer("rig", "RAM offload mode active"),
                         "Hybrid (VRAM+RAM)")
        # The clause boundary keeps a later-clause cue from suppressing.
        self.assertEqual(
            infer("rig", "VRAM, no bottleneck, offload to RAM works"),
            "Hybrid (VRAM+RAM)")


class TestMalformedTagRecovery(unittest.TestCase):
    """Wave 1A Enhancement C: post 61 closes its second block with
    "[/SUBMISSION-COMMUNITY]" — a word swap — and the standard patterns
    lose the whole submission plus its verdict prose (the opening matches,
    the closer never does, and Pass 2 never fires because the first block
    consumed the post). Recovery recognizes the typo family around the
    standard closer, conservatively: the candidate must precede the next
    block, and the content between must parse as a submission."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def _post(self, cooked, num=61):
        return {"post_number": num, "username": "tester", "id": 1,
                "created_at": "2026-01-01T00:00:00Z", "cooked": cooked}

    def _extract(self, cooked, num=61):
        """Extract, capturing stdout (recovery prints a warning)."""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            subs = self.parse.extract_submissions_from_post(
                self._post(cooked, num))
        return subs, buf.getvalue()

    POST61_SHAPE = (
        "Am I doing VRAM limbo with this?\n"
        "[COMMUNITY-SUBMISSION]\n"
        "hardware: The original Steam Deck LCD 4GB VRAM\n"
        "vram: 4GB\n"
        "model: finetuning of Qwen-3.5 9B\n"
        "backend: Koboldcpp\n"
        "speed: 11 tok/s (32 tok/s prompt processing)\n"
        "[/COMMUNITY-SUBMISSION]\n"
        "\nAnd for good measure, here a more size-appropriate model:\n"
        "[COMMUNITY-SUBMISSION]\n"
        "hardware: The original Steam Deck LCD 4GB VRAM\n"
        "vram: 4GB\n"
        "model: finetuning of Qwen-3.5 2B\n"
        "backend: Koboldcpp\n"
        "speed: 29.6 tok/s (89 tok/s prompt processing)\n"
        "[/SUBMISSION-COMMUNITY]\n"
        "\nYou may think 2 billion parameters is already too small, but "
        "that thing can still write functioning python code."
    )

    def test_word_swap_closer_is_recovered(self):
        # The exact post-61 shape: both blocks come back, prose attribution
        # stays correct (the inter-block line to block 1, the verdict to
        # the recovered block 2).
        subs, out = self._extract(self.POST61_SHAPE)
        self.assertEqual(len(subs), 2)
        self.assertEqual(subs[0]["data"]["model_name"], "finetuning of Qwen-3.5 9B")
        self.assertEqual(subs[1]["data"]["model_name"], "finetuning of Qwen-3.5 2B")
        self.assertTrue(subs[1]["marked"])
        self.assertIn("And for good measure", subs[0]["prose"])
        self.assertNotIn("2 billion", subs[0]["prose"])
        self.assertIn("2 billion parameters", subs[1]["prose"])
        # The recovery warning names the post and the malformed tag.
        self.assertIn("⚠", out)
        self.assertIn("post 61", out)
        self.assertIn("[/SUBMISSION-COMMUNITY]", out)

    def test_misplaced_slash_closer(self):
        subs, out = self._extract(
            "[COMMUNITY-SUBMISSION]\nhardware: Test GPU 8GB\nvram: 8GB\n"
            "model: TestModel\n[COMMUNITY-SUBMISSION/]", num=7)
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["data"]["model_name"], "TestModel")
        self.assertIn("post 7", out)

    def test_case_and_swap_variants(self):
        # The whole typo family recovers: lowercase swap, lowercase slash
        # variant, and the swapped-word-no-slash form.
        for closer in ("[/submission-community]", "[community-submission/]",
                       "[SUBMISSION-COMMUNITY]", "[submission-community]"):
            with self.subTest(closer=closer):
                subs, _ = self._extract(
                    "[COMMUNITY-SUBMISSION]\nhardware: Test GPU 8GB\n"
                    f"vram: 8GB\nmodel: TestModel\n{closer}")
                self.assertEqual(len(subs), 1)
                self.assertEqual(subs[0]["data"]["model_name"], "TestModel")

    def test_quick_submit_variant(self):
        subs, _ = self._extract(
            "[QUICK-SUBMIT]\nhardware: Test GPU\nvram: 8GB\n[/SUBMIT-QUICK]",
            num=9)
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["type"], "quick")

    def test_prose_only_span_is_not_recovered(self):
        # Fewer than 2 canonical field keys — not submission-like, so the
        # malformed tag is left alone (no silent prose absorption).
        subs, out = self._extract(
            "[COMMUNITY-SUBMISSION]\njust some prose, no fields here\n"
            "[/SUBMISSION-COMMUNITY]", num=11)
        self.assertEqual(subs, [])
        self.assertNotIn("⚠", out)

    def test_truncated_post_is_left_to_pass2(self):
        # An opening with NO closer of any kind: recovery needs a detected
        # closer — the existing Pass 2 (unmarked structure) is the safety
        # net, and it still fires (marked=False transparency flag).
        subs, out = self._extract(
            "[COMMUNITY-SUBMISSION]\nhardware: Test GPU 8GB\nvram: 8GB\n"
            "model: TestModel\n", num=13)
        self.assertEqual(len(subs), 1)
        self.assertFalse(subs[0]["marked"])
        self.assertNotIn("⚠", out)

    def test_recovery_does_not_cross_another_block(self):
        # A well-formed block between two malformed ones stays intact: the
        # recovery boundary is the next opening tag / consumed span.
        subs, _ = self._extract(
            "[COMMUNITY-SUBMISSION]\nhardware: A 8GB\nvram: 8GB\nmodel: MA\n"
            "[/SUBMISSION-COMMUNITY]\n"
            "[COMMUNITY-SUBMISSION]\nhardware: B 8GB\nvram: 8GB\nmodel: MB\n"
            "[/COMMUNITY-SUBMISSION]", num=15)
        self.assertEqual(len(subs), 2)
        self.assertEqual(subs[0]["data"]["model_name"], "MA")
        self.assertEqual(subs[1]["data"]["model_name"], "MB")

    def test_clean_post_is_untouched(self):
        # A well-formed post: standard extraction, no recovery, no warning.
        subs, out = self._extract(
            "[COMMUNITY-SUBMISSION]\nhardware: Test GPU 8GB\nvram: 8GB\n"
            "[/COMMUNITY-SUBMISSION]", num=17)
        self.assertEqual(len(subs), 1)
        self.assertEqual(out, "")


class TestOsDriverEmission(unittest.TestCase):
    """os_driver is a schema canonical field (detail panel) — it must be
    extracted from the block and emitted on the entry (P0-3)."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_os_driver_extracted_from_block(self):
        data = self.parse.parse_submission_block(
            "hardware: 4x AMD v620\nos_driver: Linux/ROCm\nmodel_name: qwen3.8"
        )
        self.assertEqual(data["os_driver"], "Linux/ROCm")

    def test_os_driver_placeholder_is_blanked(self):
        data = self.parse.parse_submission_block(
            "os_driver: [Windows 11 | Linux | macOS]\nmodel_name: X"
        )
        self.assertEqual(self.parse.clean_field(data["os_driver"]), "")

    def test_os_driver_genuine_bracketed_value_kept(self):
        data = self.parse.parse_submission_block("os_driver: [ROCm 6.3]")
        self.assertEqual(self.parse.clean_field(data["os_driver"]), "ROCm 6.3")

    def test_entry_carries_os_driver_end_to_end(self):
        post = {
            "cooked": "<pre><code>[COMMUNITY-SUBMISSION]\n"
                      "hardware: 4x AMD v620\n"
                      "os_driver: Linux/ROCm\n"
                      "backend: vLLM\n"
                      "model_name: qwen3.8-flash-next\n"
                      "[/COMMUNITY-SUBMISSION]</code></pre>",
            "post_number": 99,
            "username": "tester",
            "id": 1,
        }
        subs = self.parse.extract_submissions_from_post(post)
        self.assertEqual(len(subs), 1)
        self.assertFalse(self.parse.is_template_submission(subs[0]["data"]))
        self.assertEqual(subs[0]["data"]["os_driver"], "Linux/ROCm")


class TestRawScrub(unittest.TestCase):
    """scrub_placeholders blanks unfilled template values inside submission
    blocks only — genuine values, and prose outside blocks, stay verbatim."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_scrubs_burhan_block(self):
        block = (
            "[COMMUNITY-SUBMISSION]\n"
            "tier: 16-24GB\n"
            "hardware: 1x RTX-4000 Ada SFF (20 GB)\n"
            "throughput_tps: ~20-30 t/s\n"
            "prefill_tps: [Prefill tok/s (if measured)]\n"
            "ttft_cold: [Seconds for first token after cold load]\n"
            "power_draw: 75 W\n"
            "setup_notes: [Launch flags, rope/yarn config, host RAM offload, prompt prefill behavior, quirks]\n"
            "[/COMMUNITY-SUBMISSION]"
        )
        out = self.parse.scrub_placeholders(block)
        for gone in ("if measured", "seconds for", "launch flags"):
            self.assertNotIn(gone, out)
        for kept in ("tier: 16-24GB", "hardware: 1x RTX-4000 Ada SFF (20 GB)",
                     "throughput_tps: ~20-30 t/s", "power_draw: 75 W",
                     "prefill_tps:", "ttft_cold:", "setup_notes:"):
            self.assertIn(kept, out)

    def test_genuine_bracketed_values_survive(self):
        block = (
            "[COMMUNITY-SUBMISSION]\n"
            "backend: [llama-cpp]\n"
            "stable_context_tested: [8192]\n"
            "kv_cache_setting: [default]\n"
            "[/COMMUNITY-SUBMISSION]"
        )
        self.assertEqual(self.parse.scrub_placeholders(block), block)

    def test_optional_decoration_after_bracket(self):
        line = "notes:    [e.g., launch flags, quirks, anything else] (optional)\n"
        out = self.parse.scrub_placeholders("[COMMUNITY-SUBMISSION]\n" + line +
                                           "[/COMMUNITY-SUBMISSION]")
        self.assertNotIn("launch flags", out)
        self.assertIn("notes:", out)

    def test_br_separated_lines(self):
        text = ("[QUICK-SUBMIT]\nmodel_name: [Full model name + quant]<br>"
                "backend: [llama-cpp]<br>[/QUICK-SUBMIT]")
        out = self.parse.scrub_placeholders(text)
        self.assertNotIn("Full model", out)
        self.assertIn("backend: [llama-cpp]", out)

    def test_prose_outside_blocks_is_untouched(self):
        # A diff block suggesting tier options (post 7) is prose, not a
        # submission — it must survive verbatim.
        text = ("<p>There's a hole in the <code>tier</code> options:</p>\n"
                "<pre><code class=\"lang-diff\">- tier: [≤16GB | 24-32GB]\n"
                "+ tier: [≤16GB | 16-24GB | 24-32GB]\n</code></pre>")
        self.assertEqual(self.parse.scrub_placeholders(text), text)


class TestBackendNormalization(unittest.TestCase):
    """Free-text backend values normalize to a schema-legal enum value, with
    the descriptive remainder preserved (parse.py moves it into notes)."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")
        cls.schema = load_json("tools/schema.json")

    def test_free_text_after_known_backend(self):
        backend, detail = self.parse.split_backend(
            "llama.cpp vulkan with no performance tuning", self.schema)
        self.assertEqual(backend, "llama.cpp")
        self.assertEqual(detail, "vulkan with no performance tuning")

    def test_case_insensitive_match_keeps_schema_casing(self):
        backend, detail = self.parse.split_backend("ollama on a mac", self.schema)
        self.assertEqual(backend, "Ollama")
        self.assertEqual(detail, "on a mac")
        backend, detail = self.parse.split_backend(
            "vllm with tensor parallelism", self.schema)
        self.assertEqual(backend, "vLLM")
        self.assertEqual(detail, "with tensor parallelism")

    def test_already_valid_values_pass_through(self):
        self.assertEqual(self.parse.split_backend("LM Studio", self.schema),
                         ("LM Studio", ""))
        self.assertEqual(self.parse.split_backend("llama.cpp", self.schema),
                         ("llama.cpp", ""))

    def test_aliases_still_resolve(self):
        self.assertEqual(self.parse.split_backend("llama-cpp", self.schema),
                         ("llama.cpp", ""))

    def test_version_and_parenthetical_handling(self):
        # A trailing version is not detail; a parenthetical is.
        self.assertEqual(self.parse.split_backend("radiance 1.3.0", self.schema),
                         ("Radiance", ""))
        backend, detail = self.parse.split_backend(
            "vLLM (custom framework, see below)", self.schema)
        self.assertEqual(backend, "vLLM")
        self.assertEqual(detail, "custom framework, see below")

    def test_unknown_backend_is_kept_not_invented(self):
        # No known engine matches -> the cleaned text is kept as-is (the
        # caller flags a warning) and nothing is fabricated.
        backend, detail = self.parse.split_backend(
            "TotallyUnknownEngine 9.9", self.schema)
        self.assertEqual(backend, "TotallyUnknownEngine")
        self.assertEqual(detail, "")

    def test_empty_backend(self):
        self.assertEqual(self.parse.split_backend("", self.schema), ("", ""))


class TestBackendAttribution(unittest.TestCase):
    """Robustness FIX 3: backend attribution must be position- and context-
    aware, not longest-name-first.

    The old matcher picked the LONGEST backend name found anywhere in the
    text, which misattributed real posts:

    * post 54 "vLLM on ROCm ... LiteLLM API gateway" published as LiteLLM
      (the longer name) although vLLM is the engine and LiteLLM is only
      the gateway in front of it — and is mentioned LAST;
    * post 62 "oMLX supervising Splash" matched the "MLX" hiding INSIDE
      "oMLX" (no word boundary between the o and the M);
    * post 56 declared "backend: HIP (ROCm)" (a compute platform) while
      its own "engine: Strata v0.1.40.4" field named the real engine.

    Rules locked in here: word boundaries, earliest-position-wins, negation
    (hard disqualification), gateway/routing (soft disqualification —
    yields to a clean mention, still attributed when it is the sole one),
    and the engine-field rescue.
    """

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")
        cls.schema = load_json("tools/schema.json")

    def _canon(self, raw):
        return self.parse.split_backend(raw, self.schema)[0]

    # --- earliest-position-wins ------------------------------------------
    def test_first_mention_wins_over_longer_later_name(self):
        # post 54's shape: vLLM (the engine) is mentioned first; LiteLLM
        # (the longer name, and only the gateway) comes last.
        self.assertEqual(
            self._canon("vLLM on ROCm, running in Docker inside Proxmox "
                        "LXC; LiteLLM API gateway"),
            "vLLM")

    def test_fallback_is_not_the_primary(self):
        self.assertEqual(self._canon("Strata + llama.cpp fallback"), "Strata")

    # --- negation awareness (hard disqualification) -----------------------
    def test_negated_backend_never_wins(self):
        self.assertEqual(self._canon("I use vLLM, not Ollama"), "vLLM")
        self.assertEqual(self._canon("Ollama instead of vLLM"), "Ollama")
        self.assertEqual(self._canon("never tried Strata, running Ollama"),
                         "Ollama")

    # --- gateway / routing awareness (soft disqualification) --------------
    def test_gateway_framed_mention_yields_to_the_engine(self):
        # LiteLLM is framed as the API gateway; the cleanly-mentioned vLLM
        # is the backend.
        self.assertEqual(
            self._canon("vLLM on ROCm, running in Docker; LiteLLM API gateway"),
            "vLLM")

    def test_gateway_only_mention_still_attributed(self):
        # A gateway-framed name is the SOLE mention -> it is still the
        # setup's backend (soft disqualification, not a ban).
        self.assertEqual(self._canon("LiteLLM API gateway"), "LiteLLM")

    # --- word boundaries ----------------------------------------------------
    def test_mlx_inside_omlx_does_not_match(self):
        # post 62's shape: "oMLX" must NOT be stolen by the "MLX" enum
        # name (no word boundary inside the word) — the unknown name is
        # kept as-is and nothing is fabricated.
        backend, detail = self.parse.split_backend(
            "oMLX 0.7.3 (macOS manager/API/dashboard) supervising Splash "
            "1.5.0 as external GGUF engine", self.schema)
        self.assertEqual(backend, "oMLX")
        self.assertEqual(detail, "")

    def test_genuine_mlx_mention_still_matches(self):
        # The boundary guard must not break a real MLX mention ("mlx-lm"
        # has a boundary between the x and the -).
        self.assertEqual(self._canon("mlx-lm on a Mac"), "MLX")
        self.assertEqual(self._canon("MLX"), "MLX")

    # --- engine-field rescue (parse.py resolve_backend) --------------------
    def test_engine_field_rescues_platform_named_backend(self):
        # post 56: backend "HIP (ROCm)" names a compute platform; the
        # block's engine field names the real engine. The platform is kept
        # as leftover detail (it lands in the notes).
        backend, detail = self.parse.resolve_backend(
            "HIP (ROCm)", "Strata v0.1.40.4", self.schema)
        self.assertEqual(backend, "Strata")
        self.assertEqual(detail, "HIP (ROCm)")

    def test_engine_rescue_only_when_backend_names_no_known_engine(self):
        # A backend field that already names a known engine stands — the
        # engine field never overrides it.
        backend, _ = self.parse.resolve_backend(
            "vLLM on ROCm", "Strata v0.1.40.4", self.schema)
        self.assertEqual(backend, "vLLM")
        # No engine field -> the plain split_backend result (platform kept).
        backend, _ = self.parse.resolve_backend("HIP (ROCm)", "", self.schema)
        self.assertEqual(backend, "HIP")
        # Unknown backend + unknown engine -> kept as-is, nothing invented.
        backend, _ = self.parse.resolve_backend(
            "MyEngine 1.0", "MyOtherEngine 2.0", self.schema)
        self.assertEqual(backend, "MyEngine")

    # --- existing attributions unchanged (regression guard) ----------------
    def test_pre_existing_attributions_unchanged(self):
        unchanged = {
            "llama-swap (llama.cpp subprocess, ROCm/ROCm backends)": "llama-swap",
            "Strata 0.1.42 (dedicated Qwen3.8-Flash-Next engine, "
            "OpenAI/Anthropic API)": "Strata",
            "Koboldcpp 1.123.1 with Vulkan backend": "Koboldcpp",
            "Basalt v0.3.2 (source build at 52fc6e8c, CUDA 13.4)": "Basalt",
            "llama.cpp vulkan with no performance tuning": "llama.cpp",
            "vLLM (custom framework, see below)": "vLLM",
            "LiteLLM": "LiteLLM",
            "Splash": "Splash",
            "Other": "Other",
        }
        for raw, expected in unchanged.items():
            with self.subTest(raw=raw):
                self.assertEqual(self._canon(raw), expected)


class TestSentinelCleanup(unittest.TestCase):
    """B8: no-measurement sentinels must not survive into the dataset.

    Contributors write "N/A (bench.sh planned)", "TBD", "unknown", "none",
    "-", "—" in fields they did not measure. ``clean_sentinel`` (the shared
    helper in tools/site/utils.py, applied by ``clean_field`` to EVERY
    parsed field) blanks those; a genuine figure with a sentinel appended
    ("45 N/A") keeps the figure.
    """

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")
        # tools/site/utils.py is the single source of truth (importable once
        # the repo root is on sys.path, as load_tool guarantees).
        import sys
        from tests.util import ROOT
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools.site import utils
        cls.utils = utils

    # --- clean_sentinel: sentinels blanked ------------------------------
    def test_na_with_explanation_is_blank(self):
        self.assertEqual(
            self.utils.clean_sentinel("N/A (bench.sh planned)"), "")

    def test_bare_sentinels_are_blank(self):
        for v in ("N/A", "n/a", "N/A.", "TBD", "tbd", "TBD.", "unknown",
                  "Unknown", "UNKNOWN", "none", "None", "NONE", "-", "—",
                  "n/a (planned)", "TBD (will measure later)"):
            with self.subTest(value=v):
                self.assertEqual(self.utils.clean_sentinel(v), "", v)

    # --- clean_sentinel: genuine data kept ------------------------------
    def test_bullet_led_values_are_content_not_sentinels(self):
        # P3-19 (audit B6 / BUG-8): the bare dash forms are exact-match
        # only — a bullet-led value ("- ran bench.sh twice") or a CLI-flag
        # value ("-ngl 99 -fa 1", "--max-context 262144") is CONTENT. The
        # old prefix match blanked them at parse time (the launch commands
        # and setup notes the B6 fix recovered into the dataset).
        for v in ("- ran bench.sh twice", "- use flash attention",
                  "-ngl 99 -fa 1. 11.3 GB.",
                  "--max-context 262144 --kv int8",
                  "-5GB", "--- running"):
            with self.subTest(value=v):
                self.assertEqual(self.utils.clean_sentinel(v), v.strip(), v)
        # The exact-match forms still blank.
        for v in ("-", "—", "- ", " — "):
            with self.subTest(value=v):
                self.assertEqual(self.utils.clean_sentinel(v), "", v)

    def test_figure_with_appended_sentinel_keeps_figure(self):
        self.assertEqual(self.utils.clean_sentinel("45 N/A"), "45")
        self.assertEqual(self.utils.clean_sentinel("19.3 n/a"), "19.3")

    def test_genuine_values_pass_through(self):
        for v in ("19.3 s", "240k", "amdgpu", "450W stock cap",
                  "int8 (engine-native quantized KV)", "Q4_K_M"):
            with self.subTest(value=v):
                self.assertEqual(self.utils.clean_sentinel(v), v.strip(), v)

    def test_empty_and_none(self):
        self.assertEqual(self.utils.clean_sentinel(""), "")
        self.assertEqual(self.utils.clean_sentinel(None), "")

    # --- clean_field integration: every parsed field is sentinel-safe ---
    def test_clean_field_blanks_sentinel(self):
        self.assertEqual(self.parse.clean_field("N/A (bench.sh planned)"), "")
        self.assertEqual(self.parse.clean_field("TBD"), "")
        self.assertEqual(self.parse.clean_field("unknown"), "")

    def test_clean_field_keeps_figure_and_genuine_values(self):
        self.assertEqual(self.parse.clean_field("45 N/A"), "45")
        self.assertEqual(self.parse.clean_field("19.3 s"), "19.3 s")
        self.assertEqual(self.parse.clean_field("[llama-cpp]"), "llama-cpp")

    def test_clean_field_still_blanks_placeholders(self):
        # Sentinel cleanup composes with (does not replace) the P0
        # placeholder sweep.
        self.assertEqual(
            self.parse.clean_field("Prefill tok/s (if measured)"), "")


class TestTagMatching(unittest.TestCase):
    """Robustness FIX 9: curation tags match on the EXACT canonical key.

    The old fuzzy matcher (``str(post_num) in tag_id and username.lower() in
    tag_id``) let "12" match inside "post_123_bob" — one post's curation was
    silently applied to another (5 false-positive scenarios in the audit).
    Now the key must equal ``post_{post_num}_{username}`` exactly, or carry a
    suffix after an underscore boundary (live keys do: "post_26_kif_strata").
    """

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_post_12_does_not_match_post_123_tag(self):
        # The audit's headline false positive: "12" is a substring of
        # "post_123_bob" — it must NOT match.
        self.assertFalse(
            self.parse.match_tag_key("post_12_bob", "post_123_bob"))

    def test_post_123_matches_post_123_tag(self):
        self.assertTrue(
            self.parse.match_tag_key("post_123_bob", "post_123_bob"))

    def test_variant_suffix_after_boundary_is_allowed(self):
        # Live curation keys carry variant suffixes: post 26 / kif ->
        # "post_26_kif_strata" must still apply to post 26 by kif.
        self.assertTrue(
            self.parse.match_tag_key("post_26_kif", "post_26_kif_strata"))

    def test_post_number_prefix_does_not_leak(self):
        # "post_26" must not match a tag keyed for post 261 (the old fuzzy
        # matcher hit: "26" in "post_261_kif").
        self.assertFalse(
            self.parse.match_tag_key("post_26_kif", "post_261_kif"))

    def test_username_prefix_does_not_leak(self):
        # "bob" must not match a tag keyed for "bobby" — no underscore
        # boundary between them.
        self.assertFalse(
            self.parse.match_tag_key("post_26_bob", "post_26_bobby_x"))

    def test_bare_canonical_key_matches_itself(self):
        self.assertTrue(self.parse.match_tag_key("post_25_lhl", "post_25_lhl"))


class TestQualityVerdicts(unittest.TestCase):
    """Wave 2A Enhancement G: structured quality verdicts.

    Community verdicts ("Unusable, do not know Asian history", "<24GB
    champ", "this thing is nuts", suite scores) used to sit unstructured
    in prose/notes. ``extract_quality_verdicts`` finds the quality-
    assessment sentences; ``attach_quality_verdicts`` attributes them to
    the submission they clearly refer to (notes + positionally-bound
    after-prose) and flags the unattributable ones (the shared preamble
    before a multi-block post) in the notes with a "[VERDICT?]" marker.
    """

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")
        cls.schema = load_json("tools/schema.json")

    def _verdicts(self, text):
        return self.parse.extract_quality_verdicts(text)

    def _polarity(self, sentence):
        return self.parse._sentence_polarity(
            self.parse._normalize_verdict_text(sentence))

    # --- pattern categories (unit level) ---------------------------------

    def test_positive_patterns(self):
        for s in ("Honestly, this thing is nuts.",
                  "Qwen 3.8 27B continues to be my <24GB champ.",
                  "It's quite a good coder and is extremely fast.",
                  "Best \u201cleave always loaded\u201d generalist.",
                  "This is one of the most suitable model for this task.",
                  "The fact that it's hitting 200t/s+ is incredible."):
            with self.subTest(s=s):
                self.assertEqual(self._polarity(s), "positive")

    def test_negative_patterns(self):
        for s in ("Unusable, do not know Asian history, refuse to translate.",
                  "Outputs literal translation style text and difficult to "
                  "understand.",
                  "not suitable for this task.",
                  "Quite sloppy, outputs many incorrect things.",
                  "This model does not know basic culture and history.",
                  "I wasn't so impressed by its perf.",
                  "It just isn't as good as Qwen3.8 dense."):
            with self.subTest(s=s):
                self.assertEqual(self._polarity(s), "negative")

    def test_comparative_patterns(self):
        for s in ("It's better at finding the right solution.",
                  "Basalt reads slightly faster than Strata.",
                  "Same weights: +32% decode, MMLU-Pro CS 165/180 vs 167.",
                  "DeepSeek 4.1 Flash did slightly edge out the others.",
                  "Basalt may be slightly weaker here.",
                  "NVFP4 packs are 19-27% faster than the Q4 quant."):
            with self.subTest(s=s):
                self.assertEqual(self._polarity(s), "comparative")

    def test_quantified_only_is_not_a_verdict(self):
        # Bare scores / benchmark mentions with no polarity word are
        # measurements, not verdicts — the benchmark tables carry them.
        for s in ("Loop: the other three probes scored 8/8 on every lane.",
                  "Reasoning: MMLU-Pro CS 167/180, agentic fixes 35/35.",
                  "Suite score for this lane was 38/40."):
            with self.subTest(s=s):
                self.assertIsNone(self._polarity(s))

    def test_mixed_sentence(self):
        self.assertEqual(
            self._polarity("It crashes sometimes, but works perfectly "
                           "otherwise."),
            "mixed")

    # --- guards ------------------------------------------------------------

    def test_negation_guard_on_positive(self):
        # "wasn't so impressed" is NOT praise (curly apostrophe too).
        self.assertEqual(
            self._polarity("I wasn\u2019t so impressed by its perf."),
            "negative")
        self.assertEqual(
            self._polarity("I wasn't so impressed by its perf."),
            "negative")
        # A negation cue far outside the 25-char window does not suppress
        # a later genuine positive ("don't know" is about something else).
        self.assertEqual(
            self._polarity("I don't know how its Chinese is, but its "
                           "Japanese is pretty top tier for its size."),
            "mixed")

    def test_double_negation_guard_on_negative(self):
        # "never crashes" / "no crashes" are not crash verdicts (the
        # negation-cue guard); past tense "crashed" is not a pattern at
        # all (environmental incidents: "a power outage ... crashed it").
        self.assertIsNone(self._polarity("It never crashes under load."))
        self.assertIsNone(self._polarity("No crashes in 100 runs."))
        self.assertIsNone(self._polarity("It crashed during the update."))

    def test_idiom_guards(self):
        # "as best as possible" and "for good measure" are idioms.
        self.assertIsNone(
            self._polarity("It's just getting the job done as best as "
                           "possible."))
        self.assertIsNone(
            self._polarity("And for good measure, here a more "
                           "size-appropriate model:"))

    def test_quoted_citation_is_not_praise(self):
        # A quoted prompt is a citation, not the writer's verdict.
        self.assertIsNone(
            self._polarity('The probe asks for "the single best '
                           'general-purpose programming language '
                           'simultaneously.'))
        # ... but a positive OUTSIDE the quotes still counts.
        self.assertEqual(
            self._polarity('Best \u201cleave always loaded\u201d generalist.'),
            "positive")

    def test_curly_apostrophes_are_normalized_for_matching(self):
        # The negative form needs the straight-apostrophe pattern; the
        # RETURNED text stays verbatim (curly).
        vs = self._verdicts("I wasn\u2019t so impressed by its perf.")
        self.assertEqual(len(vs), 1)
        self.assertEqual(vs[0]["polarity"], "negative")
        self.assertIn("\u2019", vs[0]["text"])

    def test_sentence_split_and_min_length(self):
        vs = self._verdicts("This is also good. No verdict here at all ok? "
                            "It works perfectly.")
        self.assertEqual([v["text"] for v in vs],
                         ["This is also good.", "It works perfectly."])

    # --- aggregation --------------------------------------------------------

    def test_aggregate_polarity(self):
        agg = self.parse.aggregate_verdict_polarity
        self.assertEqual(agg(["positive", "comparative"]), "positive")
        self.assertEqual(agg(["comparative"]), "comparative")
        self.assertEqual(agg(["negative", "comparative"]), "negative")
        self.assertEqual(agg(["positive", "negative"]), "mixed")
        self.assertEqual(agg(["mixed"]), "mixed")
        self.assertIsNone(agg([]))

    # --- attachment (integration level) ------------------------------------

    def _post(self, cooked, num=1):
        return {"post_number": num, "username": "tester", "id": num,
                "created_at": "2026-01-01T00:00:00Z", "cooked": cooked}

    def _entry(self, **over):
        e = {
            "model": {"name": over.pop("model", "")},
            "backend": over.pop("backend", ""),
            "quant": over.pop("quant", ""),
            "hardware": {"description": over.pop("hardware", "")},
            "weight_precision": "",
            "notes": over.pop("notes", ""),
        }
        e.update(over)
        return e

    def _attach(self, cooked, entries, num=1):
        """Run extract + attach over a post; entries mirror the subs."""
        subs = self.parse.extract_submissions_from_post(self._post(cooked, num))
        built = list(zip(subs, entries))
        self.parse.attach_quality_verdicts(built, num, self.schema)
        return subs

    POST12_LADDER = (
        "My task is niche: historical document translation.\n"
        "[COMMUNITY-SUBMISSION]\n"
        "model_name: [DeepSeek-R1:671b]\n"
        "hardware: [RTX 5090]\n"
        "[/COMMUNITY-SUBMISSION]\n"
        "This is one of the most suitable model for this task.\n"
        "[COMMUNITY-SUBMISSION]\n"
        "model_name: [DeepSeek-V3.2:671b]\n"
        "hardware: [RTX 5090]\n"
        "[/COMMUNITY-SUBMISSION]\n"
        "Outputs literal translation style text and difficult to understand.\n"
        "[COMMUNITY-SUBMISSION]\n"
        "model_name: [GLM-5.2]\n"
        "hardware: [RTX 5090]\n"
        "[/COMMUNITY-SUBMISSION]\n"
        "Unusable, do not know Asian history, refuse to translate.\n"
    )

    def test_multi_model_ladder_each_verdict_to_its_block(self):
        # The post-12 convention: the prose between block i and block i+1
        # is block i's verdict — each submission gets its own.
        subs = self.parse.extract_submissions_from_post(
            self._post(self.POST12_LADDER, 12))
        self.assertEqual(len(subs), 3)
        entries = [self._entry(model="m", hardware="h") for _ in subs]
        self._attach(self.POST12_LADDER, entries, 12)
        self.assertEqual(entries[0]["quality_verdict"]["polarity"],
                         "positive")
        self.assertIn("most suitable", entries[0]["quality_verdict"]["text"])
        self.assertEqual(entries[1]["quality_verdict"]["polarity"],
                         "negative")
        self.assertEqual(entries[2]["quality_verdict"]["polarity"],
                         "negative")
        for e in entries:
            self.assertEqual(e["quality_verdict"]["source_post"], 12)

    def test_notes_verdict_is_attached(self):
        # The submitter's own notes are always attributable.
        cooked = ("[COMMUNITY-SUBMISSION]\n"
                  "model_name: Qwen3.8-Flash-Next\n"
                  "hardware: 2x RTX 5060 Ti\n"
                  "setup_notes: Same rig as my Strata row: +22% decode over "
                  "Basalt on Q4, and the same quality within noise.\n"
                  "[/COMMUNITY-SUBMISSION]\n")
        entries = [self._entry(model="Qwen3.8-Flash-Next",
                               hardware="2x RTX 5060 Ti", backend="Basalt")]
        self._attach(cooked, entries)
        qv = entries[0]["quality_verdict"]
        self.assertEqual(qv["polarity"], "comparative")
        self.assertIn("+22% decode over Basalt", qv["text"])

    def test_shared_preamble_is_flagged_not_attached(self):
        # Verdicts in the prose BEFORE the first block of a multi-block
        # post are not attributable -> [VERDICT?] marker, no field.
        cooked = ("the 27B UD-Q2 quant is ultra slow, but has prefill around "
                  "200t/s\n"
                  "[COMMUNITY-SUBMISSION]\n"
                  "model_name: A\n"
                  "hardware: H1\n"
                  "[/COMMUNITY-SUBMISSION]\n"
                  "[COMMUNITY-SUBMISSION]\n"
                  "model_name: B\n"
                  "hardware: H1\n"
                  "[/COMMUNITY-SUBMISSION]\n")
        entries = [self._entry(model="A", hardware="H1",
                               notes="the 27B UD-Q2 quant is ultra slow, "
                                     "but has prefill around 200t/s"),
                   self._entry(model="B", hardware="H1")]
        self._attach(cooked, entries)
        self.assertNotIn("quality_verdict", entries[0])
        self.assertIn("[VERDICT?]", entries[0]["notes"])
        self.assertNotIn("quality_verdict", entries[1])

    def test_marker_is_inserted_in_place_not_duplicated(self):
        cooked = ("ultra slow output is a real bottleneck here\n"
                  "[COMMUNITY-SUBMISSION]\n"
                  "model_name: A\n"
                  "hardware: H1\n"
                  "[/COMMUNITY-SUBMISSION]\n")
        entries = [self._entry(model="A", hardware="H1",
                               notes="ultra slow output is a real bottleneck "
                                     "here")]
        self._attach(cooked, entries)
        self.assertIn("[VERDICT?] ultra slow output", entries[0]["notes"])
        # Running the attacher twice must not double-mark.
        self.parse.attach_quality_verdicts(
            list(zip(self.parse.extract_submissions_from_post(
                self._post(cooked)), entries)), 1, self.schema)
        self.assertEqual(entries[0]["notes"].count("[VERDICT?]"), 1)

    def test_foreign_setup_sentence_is_flagged(self):
        # A single-submission post whose after-prose names ONLY a foreign
        # engine (the submission is a Mac/Splash rig) -> marker, not
        # attached.
        cooked = ("[COMMUNITY-SUBMISSION]\n"
                  "model_name: Qwen3.8-27B\n"
                  "backend: Splash\n"
                  "hardware: MacBook Pro M5 Pro 48GB\n"
                  "[/COMMUNITY-SUBMISSION]\n"
                  "For long context retrieval, Basalt is 49s vs 53s for "
                  "160K context.\n")
        entries = [self._entry(model="Qwen3.8-27B", backend="Splash",
                               hardware="MacBook Pro M5 Pro 48GB",
                               notes="For long context retrieval, Basalt is "
                                     "49s vs 53s for 160K context.")]
        self._attach(cooked, entries)
        self.assertNotIn("quality_verdict", entries[0])
        self.assertIn("[VERDICT?]", entries[0]["notes"])

    def test_deictic_comparison_about_the_submission_attaches(self):
        # "put IT at the same quality as X" judges the submission even
        # though the sentence names a foreign comparison target.
        cooked = ("[COMMUNITY-SUBMISSION]\n"
                  "model_name: Inkling-2-Mini\n"
                  "backend: Other\n"
                  "hardware: M5 Pro 16c GPU\n"
                  "[/COMMUNITY-SUBMISSION]\n"
                  "My initial bench numbers put it at the same agentic work "
                  "quality as Qwen-3.8-Flash-Next, and slightly better than "
                  "3.8-27B dense.\n")
        entries = [self._entry(model="Inkling-2-Mini", backend="Other",
                               hardware="M5 Pro 16c GPU")]
        self._attach(cooked, entries)
        qv = entries[0].get("quality_verdict")
        self.assertIsNotNone(qv)
        self.assertEqual(qv["polarity"], "comparative")

    def test_no_verdict_no_key(self):
        # A post without any assessment prose gets no quality_verdict key
        # (the field is optional — the 21-key shape is untouched).
        cooked = ("[COMMUNITY-SUBMISSION]\n"
                  "model_name: A\n"
                  "hardware: H1\n"
                  "setup_notes: Runs at 55 tok/s decode.\n"
                  "[/COMMUNITY-SUBMISSION]\n")
        entries = [self._entry(model="A", hardware="H1",
                               notes="Runs at 55 tok/s decode.")]
        self._attach(cooked, entries)
        self.assertNotIn("quality_verdict", entries[0])

    # --- Wave 2B (Item R): the explicit quality_verdict block key ---------
    #
    # The submit form's Quality assessment field emits a dedicated
    # `quality_verdict:` key (optional "[polarity]" prefix). The key is
    # AUTHORITATIVE: it replaces the prose inference for its entry, and an
    # unresolvable text folds into the notes (never a fabricated polarity).

    FORM_BLOCK = ("[COMMUNITY-SUBMISSION]\n"
                  "model_name: TestModel-27B\n"
                  "hardware: 2x RX 7900 XTX 24GB\n"
                  "quality_verdict: {verdict}\n"
                  "[/COMMUNITY-SUBMISSION]\n")

    def test_explicit_polarity_prefix_structures_verdict(self):
        cooked = self.FORM_BLOCK.format(
            verdict="[positive] Works great for coding and no crashes at 32k.")
        entries = [self._entry(model="TestModel-27B",
                               hardware="2x RX 7900 XTX 24GB")]
        self._attach(cooked, entries, 7)
        qv = entries[0]["quality_verdict"]
        self.assertEqual(qv["polarity"], "positive")
        self.assertEqual(qv["text"],
                         "Works great for coding and no crashes at 32k.")
        self.assertEqual(qv["source_post"], 7)

    def test_explicit_prefix_is_case_insensitive_and_lowercased(self):
        cooked = self.FORM_BLOCK.format(
            verdict="[Negative] It struggles on long documents.")
        entries = [self._entry(model="TestModel-27B",
                               hardware="2x RX 7900 XTX 24GB")]
        self._attach(cooked, entries)
        self.assertEqual(entries[0]["quality_verdict"]["polarity"],
                         "negative")

    def test_inferred_polarity_without_prefix(self):
        # No rating picked: the same sentence machinery infers the polarity.
        cooked = self.FORM_BLOCK.format(
            verdict="This thing is nuts — extremely fast for its size.")
        entries = [self._entry(model="TestModel-27B",
                               hardware="2x RX 7900 XTX 24GB")]
        self._attach(cooked, entries)
        qv = entries[0]["quality_verdict"]
        self.assertEqual(qv["polarity"], "positive")
        self.assertIn("nuts", qv["text"])

    def test_unresolvable_text_folds_into_notes_never_fabricates(self):
        # No rating + no verdict sentence: the words stay as prose in the
        # notes — the structured field is never invented.
        cooked = self.FORM_BLOCK.format(
            verdict="Runs on my rig with the default settings.")
        entries = [self._entry(model="TestModel-27B",
                               hardware="2x RX 7900 XTX 24GB", notes="")]
        self._attach(cooked, entries)
        self.assertNotIn("quality_verdict", entries[0])
        self.assertIn("Runs on my rig with the default settings.",
                      entries[0]["notes"])

    def test_explicit_key_replaces_prose_inference(self):
        # The key is authoritative: a [negative] rating stands even when
        # the setup_notes prose would infer a different polarity.
        cooked = ("[COMMUNITY-SUBMISSION]\n"
                  "model_name: TestModel-27B\n"
                  "hardware: 2x RX 7900 XTX 24GB\n"
                  "setup_notes: Honestly, this thing is nuts.\n"
                  "quality_verdict: [negative] Not for my workload.\n"
                  "[/COMMUNITY-SUBMISSION]\n")
        entries = [self._entry(model="TestModel-27B",
                               hardware="2x RX 7900 XTX 24GB",
                               notes="Honestly, this thing is nuts.")]
        self._attach(cooked, entries)
        qv = entries[0]["quality_verdict"]
        self.assertEqual(qv["polarity"], "negative")
        self.assertEqual(qv["text"], "Not for my workload.")

    def test_multiline_verdict_collapses_to_one_line(self):
        # The form's textarea can produce line breaks; the structured text
        # is space-joined like every other verdict (clean_prose).
        cooked = ("[COMMUNITY-SUBMISSION]\n"
                  "model_name: TestModel-27B\n"
                  "hardware: 2x RX 7900 XTX 24GB\n"
                  "quality_verdict: [mixed] Works well for chat.\n"
                  "Gets slow past 64k tokens.\n"
                  "[/COMMUNITY-SUBMISSION]\n")
        entries = [self._entry(model="TestModel-27B",
                               hardware="2x RX 7900 XTX 24GB")]
        self._attach(cooked, entries)
        qv = entries[0]["quality_verdict"]
        self.assertNotIn("\n", qv["text"])
        self.assertIn("Works well for chat. Gets slow past 64k tokens.",
                      qv["text"])

    def test_bracketed_prose_is_not_mistaken_for_a_rating(self):
        # "[W4A16] ..." is the contributor's quant styling, not a polarity —
        # the prefix regex only matches the dataset's vocabulary.
        self.assertIsNone(
            self.parse._VERDICT_POLARITY_PREFIX_RE.match(
                "[W4A16] runs on my rig with 64GB."))
        self.assertIsNone(
            self.parse._VERDICT_POLARITY_PREFIX_RE.match(
                "[llama.cpp] works fine."))
        for vocab in ("positive", "negative", "comparative", "mixed"):
            m = self.parse._VERDICT_POLARITY_PREFIX_RE.match(
                f"[{vocab}] something here.")
            self.assertIsNotNone(m, vocab)
            self.assertEqual(m.group(1), vocab)

    def test_empty_verdict_key_is_ignored(self):
        # An empty quality_verdict value produces no verdict and no fold —
        # the prose path runs exactly as before.
        cooked = ("[COMMUNITY-SUBMISSION]\n"
                  "model_name: A\n"
                  "hardware: H1\n"
                  "quality_verdict:\n"
                  "setup_notes: This thing is nuts.\n"
                  "[/COMMUNITY-SUBMISSION]\n")
        entries = [self._entry(model="A", hardware="H1",
                               notes="This thing is nuts.")]
        self._attach(cooked, entries)
        qv = entries[0]["quality_verdict"]
        self.assertEqual(qv["polarity"], "positive")  # from the notes prose

    def test_canonical_fields_include_quality_verdict(self):
        # The key must never be P1-4-folded into notes as "quality_verdict:
        # ..." — the attacher owns it exclusively.
        self.assertIn("quality_verdict", self.parse.CANONICAL_FIELDS)

    # --- candidate queue ----------------------------------------------------

    def test_candidate_gets_verdicts_list(self):
        # A prose-only post (no blocks) carries its verdicts as a LIST on
        # the candidate record (it typically judges several models).
        cooked = ("<p>I run Qwen 3.8 27B daily \u2014 it continues to be "
                  "my champ. DeepSeek 4.1 Flash did slightly edge out the "
                  "others. I wasn\u2019t so impressed by the mimo26f "
                  "perf.</p>")
        post = self._post(cooked, 25)
        post["username"] = "lhl"
        cand = self.parse.extract_candidate(post)
        self.assertIsNotNone(cand)
        vs = cand.get("quality_verdicts")
        self.assertIsNotNone(vs)
        pols = [v["polarity"] for v in vs]
        self.assertIn("positive", pols)     # champ
        self.assertIn("comparative", pols)  # edge out
        self.assertIn("negative", pols)     # wasn't so impressed
        for v in vs:
            self.assertEqual(v["source_post"], 25)

    def test_candidate_backend_scans_every_occurrence(self):
        # P3-19 (audit B20): the negative-context check scans EVERY
        # occurrence — a backend named in negative prose AND later in a
        # positive context stays a candidate (the old first-find-only
        # check let "I haven't tried X. X is great" drop X). The posts
        # clear the candidate gates (first-person setup + hardware
        # signal) so the backend extraction is what's under test.
        cooked = ("<p>I run Qwen 3.8 27B on a 4090 with llama.cpp — "
                  "I haven't tried Strata, but Strata looks promising "
                  "for hybrid rigs.</p>")
        cand = self.parse.extract_candidate(self._post(cooked, 30))
        self.assertIsNotNone(cand, "the post is a candidate")
        self.assertIn("Strata", cand["fields"].get("backend", ""))
        self.assertIn("llama.cpp", cand["fields"].get("backend", ""))
        # Negative-only stays excluded (the honest-queue contract).
        cooked2 = ("<p>I run Qwen 3.8 27B on a 4090 with llama.cpp. "
                   "I haven't tried Strata yet.</p>")
        cand2 = self.parse.extract_candidate(self._post(cooked2, 31))
        self.assertIsNotNone(cand2, "the post is a candidate")
        self.assertNotIn("Strata", cand2["fields"].get("backend", ""))
        self.assertIn("llama.cpp", cand2["fields"].get("backend", ""))

    def test_candidate_scan_is_table_free(self):
        # Table cells collapse into one giant unpunctuated "sentence" — a
        # real verdict right after a table must not be swallowed into the
        # table garbage (post 69's shape).
        cooked = ("<p>I run 2x 5060 Ti 16GB cards. Basalt may be slightly "
                  "weaker here.</p>"
                  "<table><thead><tr><th>Arm</th><th>Decode tok/s</th>"
                  "</tr></thead><tbody><tr><td>Strata</td><td>93.9</td>"
                  "</tr><tr><td>Basalt</td><td>124.2 (+32%)</td></tr>"
                  "</tbody></table>")
        post = self._post(cooked, 69)
        post["username"] = "zandobob"
        cand = self.parse.extract_candidate(post)
        self.assertIsNotNone(cand)
        vs = cand.get("quality_verdicts", [])
        texts = [v["text"] for v in vs]
        self.assertTrue(any("slightly weaker" in t for t in texts))
        # No verdict text may contain the table's cell garbage.
        for t in texts:
            self.assertNotIn("93.9", t)
            self.assertNotIn("(+32%)", t)


# ---------------------------------------------------------------------------
# Wave 2A (Enhancement H): Discourse benchmark table extraction.
# The table constants below are FROZEN COPIES of the real markup from
# data/raw/main_latest.json (posts 8, 68, 69) — the parser runs on the
# actual Discourse HTML, not synthetic tables.
# ---------------------------------------------------------------------------

TABLE8_MATRIX = '<table>\n<thead>\n<tr>\n<th>model</th>\n<th>quant</th>\n<th>dec tok/s</th>\n<th>prefill tok/s</th>\n<th>VRAM peak</th>\n<th>cold-load TTFT</th>\n<th>power peak</th>\n<th>GPU util</th>\n</tr>\n</thead>\n<tbody>\n<tr>\n<td>carnice-qwen3.6-moe-35b-a3b</td>\n<td>I-Nano</td>\n<td><strong>54.4</strong></td>\n<td>215</td>\n<td>12.7 GB</td>\n<td>19.3 s</td>\n<td>150 W</td>\n<td>99%</td>\n</tr>\n<tr>\n<td>gemma4-e4b-opus</td>\n<td>Q4_K_M</td>\n<td><strong>86.7</strong></td>\n<td>408</td>\n<td>4.9 GB</td>\n<td>0.2 s (already loaded)</td>\n<td>214 W</td>\n<td>99%</td>\n</tr>\n<tr>\n<td>qwen3.8-27b</td>\n<td>UD-Q2_K_XL</td>\n<td><strong>13.9</strong></td>\n<td>79</td>\n<td>13.8 GB</td>\n<td>4.4 s</td>\n<td>233 W</td>\n<td>100%</td>\n</tr>\n<tr>\n<td>deepseek-r1-0528-qwen3-8b</td>\n<td>Q4_K_M</td>\n<td><strong>84.4</strong></td>\n<td>490</td>\n<td>7.4 GB</td>\n<td>3.1 s</td>\n<td>268 W</td>\n<td>93%</td>\n</tr>\n<tr>\n<td>qwen3.5-4b</td>\n<td>Q4_K_M</td>\n<td><strong>96.4</strong></td>\n<td>468</td>\n<td>5.4 GB</td>\n<td>5.0 s</td>\n<td>225 W</td>\n<td>99%</td>\n</tr>\n</tbody>\n</table>'
TABLE8_NIAH = '<table>\n<thead>\n<tr>\n<th>model</th>\n<th>4k</th>\n<th>8k</th>\n<th>16k</th>\n<th>32k</th>\n<th>49k</th>\n<th>65k</th>\n</tr>\n</thead>\n<tbody>\n<tr>\n<td>carnice-qwen3.6-moe-35b-a3b</td>\n<td>–</td>\n<td>YES</td>\n<td>YES</td>\n<td>YES</td>\n<td>YES</td>\n<td>YES</td>\n</tr>\n<tr>\n<td>gemma4-e4b-opus</td>\n<td>YES</td>\n<td>YES</td>\n<td>YES</td>\n<td>YES</td>\n<td>YES</td>\n<td>–</td>\n</tr>\n<tr>\n<td>qwen3.8-27b</td>\n<td>–</td>\n<td>YES</td>\n<td>YES</td>\n<td>YES</td>\n<td>YES</td>\n<td>– (server cap via RoPE not tested)</td>\n</tr>\n<tr>\n<td>deepseek-r1-0528-qwen3-8b</td>\n<td>–</td>\n<td>YES</td>\n<td>YES (native 16k cap)</td>\n<td>–</td>\n<td>–</td>\n<td>–</td>\n</tr>\n<tr>\n<td>qwen3.5-4b</td>\n<td>YES</td>\n<td>YES</td>\n<td>YES</td>\n<td>YES</td>\n<td>–</td>\n<td>YES (native 65k cap)</td>\n</tr>\n</tbody>\n</table>'
TABLE68_SUITE = '<table>\n<thead>\n<tr>\n<th></th>\n<th>Strata</th>\n<th>Basalt</th>\n</tr>\n</thead>\n<tbody>\n<tr>\n<td>Median Decode</td>\n<td>93.9 tok/s</td>\n<td>124.2 tok/s</td>\n</tr>\n<tr>\n<td>32K Prompt Prefill</td>\n<td>2547 tok/s</td>\n<td>3032 tok/s</td>\n</tr>\n<tr>\n<td>110K Prompt Prefill</td>\n<td>3078 tok/s</td>\n<td>3468 tok/s</td>\n</tr>\n<tr>\n<td>Draft acceptance</td>\n<td>72.7%</td>\n<td>75%</td>\n</tr>\n</tbody>\n</table>'
TABLE69_INSTRUMENTS = '<table>\n<thead>\n<tr>\n<th>Instrument</th>\n<th>Strata low</th>\n<th>Basalt low</th>\n<th>Basalt xhigh</th>\n<th>Strata xhigh</th>\n</tr>\n</thead>\n<tbody>\n<tr>\n<td>conformance</td>\n<td>pass</td>\n<td><strong>fail tc-xml</strong></td>\n<td><strong>fail tc-xml</strong></td>\n<td>pass</td>\n</tr>\n<tr>\n<td>reasoning</td>\n<td><strong>167/180</strong></td>\n<td>165/180</td>\n<td>162/180</td>\n<td>163/180</td>\n</tr>\n<tr>\n<td>agentic-fix</td>\n<td>35/35</td>\n<td>35/35</td>\n<td>34/35</td>\n<td>34/35</td>\n</tr>\n<tr>\n<td>agentic-multitask</td>\n<td>3/3</td>\n<td>3/3</td>\n<td>3/3</td>\n<td>2/3</td>\n</tr>\n<tr>\n<td>loop-battery</td>\n<td><strong>38/40</strong></td>\n<td>36/40</td>\n<td>29/40</td>\n<td>30/40</td>\n</tr>\n<tr>\n<td>needle</td>\n<td>2/2</td>\n<td>2/2</td>\n<td>2/2</td>\n<td>2/2</td>\n</tr>\n<tr>\n<td>sleuth</td>\n<td>3/4</td>\n<td>3/4</td>\n<td>3/4</td>\n<td>2/4</td>\n</tr>\n<tr>\n<td>Suite wall time</td>\n<td>133 min</td>\n<td>72 min</td>\n<td>209 min</td>\n<td>261 min (excluding a 17-min stall)</td>\n</tr>\n</tbody>\n</table>'
TABLE19_CHANGELOG = '<table>\n<thead>\n<tr>\n<th>Section</th>\n<th>Change</th>\n</tr>\n</thead>\n<tbody>\n<tr>\n<td>Tiers</td>\n<td>Added Tier 2 (16-24GB). Renumbered to 6 total tiers.</td>\n</tr>\n<tr>\n<td>Matrix columns</td>\n<td>Added “Weight Precision” and “Status” (confidence) and “Lifecycle” columns</td>\n</tr>\n<tr>\n<td>GPU Quick-Lookup</td>\n<td>NEW — 40+ specific GPUs mapped to tiers</td>\n</tr>\n<tr>\n<td>Use-Case Index</td>\n<td>NEW — 10 task types cross-referenced to best models</td>\n</tr>\n<tr>\n<td>Supporting Software</td>\n<td>NEW — All-in-one apps, chat frontends, coding agents, agent frameworks, orchestration</td>\n</tr>\n<tr>\n<td>Hardware Notes</td>\n<td>Expanded AMD section (Radeon VII, 7900 XT/XTX, MI210/MI250/MI300X). Added Apple unified memory notes.</td>\n</tr>\n<tr>\n<td>Non-GGUF Guide</td>\n<td>Added Unsloth Desktop as Option D. Clarified vLLM launch commands.</td>\n</tr>\n<tr>\n<td>Models</td>\n<td>Added ukisai/Swift-1.5-Qwen3.8-27b and ukisai/Swift-1.5-Qwen3.8-Flash-Next across Tiers 2-6</td>\n</tr>\n<tr>\n<td>Community Data</td>\n<td>Formalized s1ugh34d (Radeon VII), digitalscream (R9700), Patrick_M (96GB LiteLLM), manoreken2 (1TB hybrid) submissions</td>\n</tr>\n<tr>\n<td>KV Cache Rule</td>\n<td>Added “Batch/Unattended Workloads” as acceptable quantization case</td>\n</tr>\n<tr>\n<td>Real-World Constraints</td>\n<td>NEW — power, thermals, PCIe, RAM, storage, OS maturity</td>\n</tr>\n<tr>\n<td>Changelog</td>\n<td>NEW — version tracking for future updates</td>\n</tr>\n<tr>\n<td>Post <span class="hashtag-raw">#2</span></td>\n<td>Added “Start Here” decision flow, Quick Submit (30-sec template), Backend Selection Guide</td>\n</tr>\n</tbody>\n</table>'
TABLE69_SERVERS = '<table>\n<thead>\n<tr>\n<th>Server</th>\n<th>Version</th>\n<th>Quant</th>\n<th>MTP</th>\n</tr>\n</thead>\n<tbody>\n<tr>\n<td>Strata</td>\n<td>0.2.13.1</td>\n<td>Unsloth UD-Q4_K_XL GGUF</td>\n<td>Built-in</td>\n</tr>\n<tr>\n<td>Basalt</td>\n<td>0.3.2+57</td>\n<td>UD-Q4_K_XL (the above gguf, converted</td>\n<td>stock MTP layer</td>\n</tr>\n</tbody>\n</table>'

class TestBenchmarkTables(unittest.TestCase):
    """Wave 2A Enhancement H: <table> markup in data threads was 100% lost
    (cells collapsed into an unpunctuated prose line). The extractor
    recovers benchmark tables conservatively: a GATE (metric headers /
    metric row labels / >=50% metric cells / the NIAH shape) and a
    determinable ORIENTATION (column / row). Changelog tables and
    server-version tables are refused; ambiguous orientations are
    refused. Column-oriented tables that map 1:1 onto a post's submissions
    attach per-row; everything else banks into post_benchmarks."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def _table(self, html, idx=0):
        tables = self.parse.extract_html_tables(html)
        self.assertGreaterEqual(len(tables), idx + 1)
        return tables[idx]

    # --- HTML parsing ---------------------------------------------------

    def test_extract_html_tables_real_markup(self):
        tables = self.parse.extract_html_tables(
            "<p>LLM prose surround the benchmark</p>" + TABLE8_MATRIX
            + TABLE8_NIAH)
        self.assertEqual(len(tables), 2)
        self.assertEqual(tables[0]["headers"],
                         ["model", "quant", "dec tok/s", "prefill tok/s",
                          "VRAM peak", "cold-load TTFT", "power peak",
                          "GPU util"])
        self.assertEqual(len(tables[0]["rows"]), 5)
        # <strong> inside a cell is stripped; the text stays verbatim.
        self.assertEqual(tables[0]["rows"][0][0], "carnice-qwen3.6-moe-35b-a3b")
        self.assertEqual(tables[0]["rows"][0][2], "54.4")
        self.assertEqual(tables[0]["rows"][4][0], "qwen3.5-4b")
        # The NIAH ladder: model header + depth columns.
        self.assertEqual(tables[1]["headers"][0], "model")
        for h in tables[1]["headers"][1:]:
            self.assertRegex(h, r"^\d+k$")
        self.assertEqual(len(tables[1]["rows"]), 5)

    def test_no_tables_is_empty(self):
        self.assertEqual(self.parse.extract_html_tables("<p>prose</p>"), [])
        self.assertEqual(self.parse.extract_html_tables(""), [])

    # --- classification gate ---------------------------------------------

    def test_classify_real_tables(self):
        c = self.parse.classify_benchmark_table
        self.assertEqual(c(self._table(TABLE8_MATRIX)), "column")
        self.assertEqual(c(self._table(TABLE8_NIAH)), "niah")
        self.assertEqual(c(self._table(TABLE68_SUITE)), "row")
        # The instrument/score table: metric ROW labels (needle, wall
        # time) + arm columns -> row-oriented.
        self.assertEqual(c(self._table(TABLE69_INSTRUMENTS)), "row")
        # Refused: the changelog table (Section|Change — prose cells).
        self.assertIsNone(c(self._table(TABLE19_CHANGELOG)))
        # Refused: the server-version table (Server|Version|Quant|MTP).
        self.assertIsNone(c(self._table(TABLE69_SERVERS)))

    def test_ambiguous_orientation_refused(self):
        # A Task|arm-name table (post 69's agentic shape): metric-ish
        # cells but no determinable orientation -> refused, not guessed.
        html = ("<table><thead><tr><th>Task</th><th>Strata low</th>"
                "<th>Basalt low</th></tr></thead><tbody>"
                "<tr><td>cpufreq-driver</td><td>solved (3.6 min)</td>"
                "<td>solved (3.0 min)</td></tr>"
                "<tr><td>ingest-disk</td><td>solved (3.1 min)</td>"
                "<td>solved (3.0 min)</td></tr>"
                "</tbody></table>")
        self.assertIsNone(
            self.parse.classify_benchmark_table(self._table(html)))

    def test_empty_corner_row_table_classified(self):
        # An empty corner header is the row-label-table signature: score
        # cells + arm columns -> row-oriented (post 75's agentic table).
        html = ("<table><thead><tr><th></th><th>DQ6_K</th><th>DQ8</th>"
                "</tr></thead><tbody>"
                "<tr><td>agentic-fix</td><td>34/35</td><td>35/35</td></tr>"
                "<tr><td>sleuth</td><td>2/4</td><td>3/4</td></tr>"
                "<tr><td>fix + multitask wall time</td><td>7.0 + 4.0 min</td>"
                "<td>8.2 + 4.2 min</td></tr>"
                "</tbody></table>")
        self.assertEqual(
            self.parse.classify_benchmark_table(self._table(html)), "row")

    # --- metric naming ----------------------------------------------------

    def test_metric_aliases_and_slugs(self):
        slug = self.parse._metric_slug
        self.assertEqual(slug("dec tok/s"), "decode_tps")
        self.assertEqual(slug("Decode tok/s (median)"), "decode_tps")
        self.assertEqual(slug("Reasoning decode tok/s"), "decode_tps")
        self.assertEqual(slug("32K prefill tok/s"), "prefill_tps")
        self.assertEqual(slug("VRAM peak"), "vram_peak")
        self.assertEqual(slug("cold-load TTFT"), "ttft_cold")
        self.assertEqual(slug("power peak"), "power_peak")
        self.assertEqual(slug("GPU util"), "gpu_util")
        self.assertEqual(slug("Draft accept"), "draft_accept")
        # No alias -> deterministic slug.
        self.assertEqual(slug("conflicting-opt"), "conflicting_opt")
        self.assertEqual(slug("Reasoning /180"), "reasoning_180")
        self.assertEqual(slug("Byte-Identical Output to Strata"),
                         "byte_identical_output_to_strata")

    def test_value_unit_splitting(self):
        su = self.parse._split_value_unit
        self.assertEqual(su("93.9 tok/s"), ("93.9", "tok/s"))
        self.assertEqual(su("12.7 GB"), ("12.7", "GB"))
        self.assertEqual(su("99%"), ("99", "%"))
        self.assertEqual(su("19.3 s"), ("19.3", "s"))
        self.assertEqual(su("133 min"), ("133", "min"))
        # Richer cells stay verbatim (no unit split).
        self.assertEqual(su("124.2 (+32%)"), ("124.2 (+32%)", ""))
        self.assertEqual(su("0.2 s (already loaded)"),
                         ("0.2 s (already loaded)", ""))
        self.assertEqual(su("found, 53 s"), ("found, 53 s", ""))
        self.assertEqual(su("167/180"), ("167/180", ""))
        self.assertEqual(su("YES (native 16k cap)"),
                         ("YES (native 16k cap)", ""))

    # --- entry generation (real markup) -----------------------------------

    def test_column_entries_real_matrix(self):
        grouped = self.parse.benchmark_entries(
            self._table(TABLE8_MATRIX), "column", 8)
        self.assertEqual(len(grouped), 5)
        row0 = {e["metric"]: e for e in grouped[0]}
        self.assertEqual(row0["decode_tps"]["value"], "54.4")
        self.assertEqual(row0["prefill_tps"]["value"], "215")
        self.assertEqual(row0["vram_peak"]["value"], "12.7")
        self.assertEqual(row0["vram_peak"]["unit"], "GB")
        self.assertEqual(row0["ttft_cold"]["value"], "19.3")
        self.assertEqual(row0["ttft_cold"]["unit"], "s")
        self.assertEqual(row0["power_peak"]["value"], "150")
        self.assertEqual(row0["power_peak"]["unit"], "W")
        self.assertEqual(row0["gpu_util"]["value"], "99")
        self.assertEqual(row0["gpu_util"]["unit"], "%")
        # The quant column is row IDENTITY (a field), never a metric.
        self.assertNotIn("quant", row0)
        self.assertEqual(row0["decode_tps"]["quant"], "I-Nano")
        self.assertEqual(row0["decode_tps"]["source_post"], 8)
        self.assertEqual(row0["decode_tps"]["model"],
                         "carnice-qwen3.6-moe-35b-a3b")

    def test_niah_entries_real_ladder(self):
        grouped = self.parse.benchmark_entries(
            self._table(TABLE8_NIAH), "niah", 8)
        self.assertEqual(len(grouped), 5)
        row0 = grouped[0]
        self.assertEqual(len(row0), 6)
        self.assertEqual([e["context"] for e in row0],
                         ["4k", "8k", "16k", "32k", "49k", "65k"])
        self.assertTrue(all(e["metric"] == "niah_retrieval" for e in row0))
        self.assertEqual(row0[0]["value"], "\u2013")   # untested rung
        self.assertEqual(row0[1]["value"], "YES")
        # Annotated cells stay verbatim.
        q27 = grouped[2]
        self.assertIn("server cap", q27[5]["value"])
        deep = grouped[3]
        self.assertIn("native 16k cap", deep[2]["value"])

    def test_row_entries_real_suite_tables(self):
        # Post 68: the Strata-vs-Basalt comparison (arms are columns).
        entries = self.parse.benchmark_entries(
            self._table(TABLE68_SUITE), "row", 68)
        # Keyed with the context: the two prefill rows (32K / 110K) share
        # the prefill_tps alias and differ only by their depth.
        by = {(e["model"], e["metric"], e.get("context", "")): e
              for e in entries}
        self.assertEqual(by[("Strata", "median_decode", "")]["value"], "93.9")
        self.assertEqual(by[("Strata", "median_decode", "")]["unit"], "tok/s")
        self.assertEqual(by[("Basalt", "median_decode", "")]["value"], "124.2")
        self.assertEqual(by[("Strata", "prefill_tps", "32k")]["value"], "2547")
        self.assertEqual(by[("Basalt", "prefill_tps", "32k")]["value"], "3032")
        self.assertEqual(by[("Basalt", "prefill_tps", "110k")]["value"], "3468")
        self.assertEqual(by[("Basalt", "draft_accept", "")]["value"], "75")
        self.assertEqual(by[("Basalt", "draft_accept", "")]["unit"], "%")
        self.assertEqual(len(entries), 8)  # 4 rows x 2 arms, nothing lost
        # Post 69: the instrument/suite-score table.
        e69 = self.parse.benchmark_entries(
            self._table(TABLE69_INSTRUMENTS), "row", 69)
        by69 = {(e["model"], e["metric"]): e for e in e69}
        self.assertEqual(by69[("Strata low", "reasoning")]["value"], "167/180")
        self.assertEqual(by69[("Basalt low", "loop_battery")]["value"], "36/40")
        self.assertEqual(by69[("Strata low", "conformance")]["value"], "pass")
        self.assertEqual(by69[("Basalt low", "conformance")]["value"],
                         "fail tc-xml")

    # --- row-label matching -------------------------------------------------

    def test_row_matches_entry(self):
        m = self.parse._row_matches_entry
        entry = {"model": {"name": "samuelcardillo/Carnice-Qwen3.6-MoE-35B-A3B (I-Nano)"},
                 "backend": "llama-swap", "quant": "GGUF I-Nano"}
        self.assertTrue(m("carnice-qwen3.6-moe-35b-a3b", entry))
        self.assertFalse(m("gemma4-e4b-opus", entry))
        # Substring in either direction counts.
        self.assertTrue(
            m("bartowski/Qwen_Qwen3.5-4B-GGUF",
              {"model": {"name": "qwen3.5-4b"}, "backend": "", "quant": ""}))
        # >=50% token overlap counts (gemma row vs the deadbydawn repo).
        gemma_entry = {"model": {"name": "deadbydawn101/gemma-4-E4B-Agentic-Opus-Reasoning-GeminiCLI-GGUF"},
                       "backend": "", "quant": ""}
        self.assertTrue(m("gemma4-e4b-opus", gemma_entry))

    # --- attachment integration ---------------------------------------------

    def _post8_cooked(self):
        blocks = []
        for name in ("samuelcardillo/Carnice-Qwen3.6-MoE-35B-A3B (I-Nano)",
                     "deadbydawn101/gemma-4-E4B-Agentic-Opus-Reasoning-GeminiCLI-GGUF",
                     "unsloth/Qwen3.8-27B-GGUF (UD-Q2_K_XL)",
                     "MaziyarPanahi/DeepSeek-R1-0528-Qwen3-8B-GGUF",
                     "bartowski/Qwen_Qwen3.5-4B-GGUF"):
            blocks.append("[COMMUNITY-SUBMISSION]\nmodel_name: " + name
                          + "\nhardware: Radeon VII 16GB HBM2 (gfx906)"
                          + "\n[/COMMUNITY-SUBMISSION]\n")
        return ("<p>LLM prose surround the benchmark</p>" + TABLE8_MATRIX
                + TABLE8_NIAH + "<p>submissions</p>" + "".join(blocks))

    def _built_for(self, post):
        subs = self.parse.extract_submissions_from_post(post)
        built = []
        for i, sub in enumerate(subs):
            entry = {"id": f"post_{post['post_number']}_t_{i}",
                     "model": {"name": sub["data"].get("model_name", "")},
                     "backend": "llama-swap", "quant": "",
                     "hardware": {"description": "Radeon VII"},
                     "notes": ""}
            built.append((sub, entry))
        return built

    def test_post8_matrix_and_niah_attach_per_submission(self):
        post = {"post_number": 8, "username": "s1ugh34d", "id": 8,
                "created_at": "2026-01-01T00:00:00Z",
                "cooked": self._post8_cooked()}
        built = self._built_for(post)
        self.assertEqual(len(built), 5)
        pb = []
        self.parse.attach_benchmark_tables(post, built, pb)
        self.assertEqual(pb, [])  # both tables attached, nothing banked
        for _sub, entry in built:
            benchmarks = entry.get("benchmarks", [])
            self.assertEqual(len(benchmarks), 12)  # 6 metrics + 6 NIAH
        first = built[0][1]["benchmarks"]
        metrics = {e["metric"]: e for e in first
                   if e["metric"] != "niah_retrieval"}
        self.assertEqual(metrics["decode_tps"]["value"], "54.4")
        self.assertEqual(metrics["vram_peak"]["unit"], "GB")
        niah = [e for e in first if e["metric"] == "niah_retrieval"]
        self.assertEqual(len(niah), 6)
        self.assertEqual(niah[0]["context"], "4k")

    def test_row_oriented_table_banks_to_post_benchmarks(self):
        # Post 68's shape: a row-oriented suite table in a post whose
        # submission is a different machine entirely -> post_benchmarks.
        cooked = ("<p>While that testing runs, I can give you my Mac "
                  "numbers:</p>[COMMUNITY-SUBMISSION]\nmodel_name: "
                  "Qwen3.8-27B\nbackend: Splash\nhardware: MacBook Pro "
                  "M5 Pro 48GB\n[/COMMUNITY-SUBMISSION]" + TABLE68_SUITE)
        post = {"post_number": 68, "username": "zandobob", "id": 68,
                "created_at": "2026-01-01T00:00:00Z", "cooked": cooked}
        built = self._built_for(post)
        pb = []
        self.parse.attach_benchmark_tables(post, built, pb)
        self.assertNotIn("benchmarks", built[0][1])
        self.assertEqual(len(pb), 8)  # 4 metric rows x 2 arms
        self.assertEqual(pb[0]["source_post"], 68)
        self.assertEqual(pb[0]["model"], "Strata")

    def test_tables_without_submissions_bank(self):
        # Post 69's shape: benchmark tables in a post with no submission
        # block -> everything banks.
        cooked = "<p>Alright, got initial numbers.</p>" + TABLE69_INSTRUMENTS
        post = {"post_number": 69, "username": "zandobob", "id": 69,
                "created_at": "2026-01-01T00:00:00Z", "cooked": cooked}
        pb = []
        self.parse.attach_benchmark_tables(post, [], pb)
        self.assertTrue(pb)
        self.assertTrue(all(e["source_post"] == 69 for e in pb))
        by = {(e["model"], e["metric"]): e for e in pb}
        self.assertEqual(by[("Strata low", "reasoning")]["value"], "167/180")

    def test_refused_table_attaches_nothing(self):
        # The changelog table (Section|Change) fails the gate -> nothing.
        cooked = ("[COMMUNITY-SUBMISSION]\nmodel_name: A\nhardware: H\n"
                  "[/COMMUNITY-SUBMISSION]" + TABLE19_CHANGELOG)
        post = {"post_number": 19, "username": "madgoat", "id": 19,
                "created_at": "2026-01-01T00:00:00Z", "cooked": cooked}
        built = self._built_for(post)
        pb = []
        self.parse.attach_benchmark_tables(post, built, pb)
        self.assertEqual(pb, [])
        self.assertNotIn("benchmarks", built[0][1])

    def test_mismatched_rows_bank_instead_of_attaching(self):
        # A column-oriented table whose row labels do NOT match the
        # submissions banks (never force-fits a wrong row).
        cooked = ("[COMMUNITY-SUBMISSION]\nmodel_name: SomeOtherModel\n"
                  "hardware: H1\n[/COMMUNITY-SUBMISSION]" + TABLE8_MATRIX)
        post = {"post_number": 99, "username": "tester", "id": 99,
                "created_at": "2026-01-01T00:00:00Z", "cooked": cooked}
        built = self._built_for(post)
        pb = []
        self.parse.attach_benchmark_tables(post, built, pb)
        self.assertNotIn("benchmarks", built[0][1])
        self.assertEqual(len(pb), 5 * 6)  # 5 rows x 6 metric columns
        self.assertTrue(all(e["source_post"] == 99 for e in pb))


class TestLaunchCommands(unittest.TestCase):
    """Wave 2A Enhancement I: real launch-command capture.

    Submitters supply exact working commands (#17 full llama-server argv,
    #56 complete Strata JSON config, #55 GGML env block, #70 lemonade
    flags) and the site used to ignore them, fabricating template commands
    instead. ``_scan_command_runs`` finds command RUNS in a block's
    unfolded lines (a run starts with a tool/flag/env assignment and needs
    >=2 command-like tokens; prose never starts a run; a value may only
    attach to a flag/env/subcommand — "-c 32768. 12.7 GB." stops before the
    VRAM remark); body <pre> code blocks that are not submission blocks
    contribute command runs or engine-config JSON. ``attach_launch_commands``
    writes ``launch_command: {raw, backend, notes}`` — multi-line runs keep
    their line structure, alternates are noted.
    """

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def _runs(self, block):
        return self.parse._scan_command_runs(block.splitlines())

    def _entry(self, backend="llama.cpp", model="TestModel"):
        return {"id": "t_0", "model": {"name": model}, "backend": backend,
                "quant": "", "hardware": {"description": "H1"},
                "notes": ""}

    def _post(self, cooked, num=17, user="tester"):
        return {"post_number": num, "username": user, "id": num,
                "created_at": "2026-01-01T00:00:00Z", "cooked": cooked}

    def _built(self, post):
        subs = self.parse.extract_submissions_from_post(post)
        built = []
        for i, sub in enumerate(subs):
            built.append((sub, self._entry()))
        return built

    # --- the four audit formats ------------------------------------------

    def test_full_llama_server_argv(self):
        # Post 17's shape: the whole setup_notes is one llama-server line
        # (bracket-wrapped; the brackets come off in the captured raw).
        block = ("setup_notes: [llama-server --model C:/hf/model.gguf "
                 "--ctx-size 16384 --flash-attn on --parallel 1 "
                 "--port 8888]")
        runs = self._runs(block)
        self.assertEqual(len(runs), 1)
        text, field, tool = runs[0]
        self.assertEqual(tool, "llama-server")
        self.assertEqual(field, "setup_notes")
        self.assertTrue(text.startswith("llama-server --model C:/hf/model.gguf"))
        self.assertIn("--port 8888", text)

    def test_ggml_env_block_stays_multiline(self):
        # Post 55's shape: env assignments with backslash continuations —
        # the run keeps its line structure (copy-pasteable).
        block = ("setup_notes: \n"
                 "- additional arguments -\n"
                 " GGML_CUDA_ALLREDUCE=internal \\\n"
                 " GGML_CUDA_AR_WIRE=q8_0 \\\n"
                 " --spec-draft-n-max 4")
        runs = self._runs(block)
        self.assertEqual(len(runs), 1)
        text, field, tool = runs[0]
        self.assertEqual(text.count("\n"), 2)
        self.assertEqual(field, "setup_notes")
        self.assertIsNone(tool)
        self.assertIn("GGML_CUDA_ALLREDUCE=internal \\", text)
        self.assertTrue(text.endswith("--spec-draft-n-max 4"))

    def test_lemonade_flag_run(self):
        # Post 70's shape: flags for a GUI's "additional options" box —
        # the prose lead-in never starts a run; the flag line does.
        block = ("setup_notes: Downloade with lemonade, set context size to "
                 "100000, use these options in the additional back end "
                 "options box:\n"
                 "--flash-attn on --spec-draft-n-max 2 --spec-type "
                 "draft-mtp -ctk q8_0 -ctv q8_0 --parallel 1")
        runs = self._runs(block)
        self.assertEqual(len(runs), 1)
        self.assertEqual(
            runs[0][0],
            "--flash-attn on --spec-draft-n-max 2 --spec-type draft-mtp "
            "-ctk q8_0 -ctv q8_0 --parallel 1")

    def test_engine_config_json(self):
        # Post 56's shape: a body code block carrying the full Strata
        # config. The JSON args are NOT mistaken for a command run (each
        # token sits on its own line), and the config is recognized.
        cooked = ('<pre><code class="lang-auto">strata-test.json\n{\n'
                  '  "exe": "/home/user/Strata/engine/strata",\n'
                  '  "args": ["--pack", "/packs/x"],\n'
                  '  "env": {"STRATA_PREFILL_RING": "384"},\n'
                  '  "port": 8080\n}\n</code></pre>')
        blocks = self.parse.extract_body_code_blocks(cooked)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(
            self.parse._scan_command_runs(blocks[0][1].splitlines()), [])
        self.assertEqual(
            self.parse._engine_config_backend(blocks[0][1]), "Strata")

    # --- conservatism -------------------------------------------------------

    def test_prose_is_not_a_command(self):
        # A lone tool mention in prose is not a command (<2 command-like).
        self.assertEqual(
            self._runs("notes: llama-swap \u2192 llama.cpp (ROCm/Vulkan)"), [])
        # A tool followed by bare prose is not a command: values may not
        # attach to a tool ("Strata and Basalt Q4" in a sentence).
        self.assertEqual(
            self._runs("notes: Same rig as my Strata and Basalt Q4 rows"), [])
        # A flag run stops before a trailing VRAM remark (post 42's shape:
        # a value may not follow a value).
        runs = self._runs("notes: -ngl 99 -fa 1. 12.7 GB.")
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0][0], "-ngl 99 -fa 1")
        self.assertEqual(runs[0][1], "notes")

    def test_multiple_commands_both_captured(self):
        runs = self._runs("setup_notes: llama-server -m a.gguf -ngl 99\n"
                          "ollama run llama3.1:8b")
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[0][2], "llama-server")
        self.assertEqual(runs[1][2], "ollama")

    def test_submission_block_pre_is_not_a_body_block(self):
        cooked = ('<pre><code>[COMMUNITY-SUBMISSION]\nmodel_name: A\n'
                  '[/COMMUNITY-SUBMISSION]</code></pre>')
        self.assertEqual(self.parse.extract_body_code_blocks(cooked), [])

    # --- attachment ----------------------------------------------------------

    def test_attach_block_command_end_to_end(self):
        cooked = ("[COMMUNITY-SUBMISSION]\n"
                  "model_name: DeepSeek-V4-Pro\n"
                  "hardware: RTX 4090 24GB\n"
                  "backend: llama.cpp (custom build)\n"
                  "setup_notes: [llama-server --model C:/hf/m.gguf "
                  "-ngl 99 --port 8888]\n"
                  "[/COMMUNITY-SUBMISSION]\n")
        post = self._post(cooked)
        built = self._built(post)
        warnings = []
        self.parse.attach_launch_commands(post, built, warnings)
        lc = built[0][1].get("launch_command")
        self.assertIsNotNone(lc)
        self.assertEqual(lc["raw"],
                         "llama-server --model C:/hf/m.gguf -ngl 99 "
                         "--port 8888")
        self.assertEqual(lc["backend"], "llama.cpp")
        self.assertIn("setup notes", lc["notes"])
        self.assertEqual(warnings, [])

    def test_attach_config_from_body_block(self):
        cooked = ("[COMMUNITY-SUBMISSION]\n"
                  "model_name: Qwen3.8-Flash-Next\n"
                  "hardware: 2x RX 7900 XT\n"
                  "engine: Strata v0.1.40.4\n"
                  "[/COMMUNITY-SUBMISSION]\n"
                  'Full config -\n<pre><code class="lang-auto">strata-cfg.json'
                 '\n{\n  "exe": "/home/user/Strata/engine/strata",\n'
                 '  "args": ["--pack", "/packs/x"],\n'
                 '  "env": {"STRATA_PREFILL_RING": "384"},\n'
                 '  "port": 8080\n}\n</code></pre>')
        post = self._post(cooked, num=56, user="lambda")
        built = self._built(post)
        warnings = []
        self.parse.attach_launch_commands(post, built, warnings)
        lc = built[0][1].get("launch_command")
        self.assertIsNotNone(lc)
        self.assertIn("strata-cfg.json", lc["raw"])
        self.assertIn('"exe"', lc["raw"])
        self.assertEqual(lc["backend"], "Strata")
        self.assertIn("config", lc["notes"])

    def test_attach_primary_plus_alternates(self):
        cooked = ("[COMMUNITY-SUBMISSION]\n"
                  "model_name: A\nhardware: H1\n"
                  "setup_notes: llama-server -m a.gguf -ngl 99\n"
                  "[/COMMUNITY-SUBMISSION]\n"
                  "<pre><code>vllm serve test/model --max-model-len 8192"
                  "</code></pre>")
        post = self._post(cooked)
        built = self._built(post)
        warnings = []
        self.parse.attach_launch_commands(post, built, warnings)
        lc = built[0][1].get("launch_command")
        self.assertIsNotNone(lc)
        self.assertTrue(lc["raw"].startswith("llama-server"))
        self.assertIn("Alternates:", lc["notes"])
        self.assertIn("vllm serve", lc["notes"])

    def test_attach_without_submissions_warns(self):
        cooked = "<pre><code>llama-server -m a.gguf -ngl 99</code></pre>"
        post = self._post(cooked)
        warnings = []
        self.parse.attach_launch_commands(post, [], warnings)
        self.assertTrue(warnings)
        self.assertIn("post 17", warnings[0])


class TestMissingOpeningRecovery(unittest.TestCase):
    """Wave 2A Enhancement J: missing-OPENING-tag recovery.

    Post 42's Qwen3.6 35B-A3B block (84 t/s) lost its submission because
    its opening tag went missing: the block's <pre> starts with a stray
    "[/COMMUNITY-SUBMISSION]" (an extra closer pasted at the head) and
    ends with its real closer — the standard patterns jump from the
    previous block to the NEXT opening tag, and the untagged block
    between is gone (its text used to pollute the previous entry's notes
    as "after prose"). Wave 1A recovers the mirror case (opening intact,
    closer malformed); _recover_missing_openers is the complementary
    backward pass: every unconsumed closer gets the region before it, and
    that region is recovered only when it parses as a submission (>=2
    canonical keys AND a first line that is a key line).
    """

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def _post(self, cooked, num=42):
        return {"post_number": num, "username": "tester", "id": num,
                "created_at": "2026-01-01T00:00:00Z", "cooked": cooked}

    def _extract(self, cooked, num=42):
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            subs = self.parse.extract_submissions_from_post(
                self._post(cooked, num))
        return subs, buf.getvalue()

    POST42_SHAPE = (
        "[COMMUNITY-SUBMISSION]\n"
        "hardware: [1x RX 6800 XT 16GB + Ryzen 7 7700X]\n"
        "model_name: [gpt-oss 20B]\n"
        "speed: [131 t/s]\n"
        "[/COMMUNITY-SUBMISSION]\n"
        "[/COMMUNITY-SUBMISSION]\n"   # the stray extra closer (head of the
                                       # block's <pre> in the real post)
        "hardware: 1x RX 6800 XT 16GB + Ryzen 7 7700X\n"
        "vram: <=16\n"
        "model: Qwen3.6 35B-A3B\n"
        "backend: llama.cpp (ROCm, build b10066)\n"
        "quant: IQ3_S (Unsloth UD)\n"
        "speed: 84 t/s generation, 1722 t/s prompt\n"
        "use_case: coding\n"
        "notes: -ngl 99 -fa 1. 12.7 GB.\n"
        "[/COMMUNITY-SUBMISSION]\n"   # the surviving real closer
        "[COMMUNITY-SUBMISSION]\n"
        "hardware: [1x RX 6800 XT 16GB]\n"
        "model_name: [Gemma 4 26B-A4B]\n"
        "speed: [73 t/s]\n"
        "[/COMMUNITY-SUBMISSION]\n"
    )

    def test_post42_shape_recovered(self):
        subs, out = self._extract(self.POST42_SHAPE)
        self.assertEqual(len(subs), 3)
        # The recovered block sits between its neighbours (span order).
        self.assertEqual(subs[1]["data"].get("model_name"), "Qwen3.6 35B-A3B")
        self.assertEqual(subs[1]["data"].get("throughput_tps"),
                         "84 t/s generation, 1722 t/s prompt")
        self.assertEqual(subs[1]["data"].get("quant_package"),
                         "IQ3_S (Unsloth UD)")
        self.assertTrue(subs[1]["marked"])
        self.assertIn("missing opening tag", out)
        self.assertIn("post 42", out)

    def test_recovered_block_does_not_pollute_neighbours(self):
        subs, _out = self._extract(self.POST42_SHAPE)
        # The orphan closer + untagged text must NOT leak into the
        # previous entry's after-prose (the span starts AT the orphan
        # closer, so the malformed token stays out of every prose region).
        for sub in subs:
            self.assertNotIn("[/COMMUNITY", sub["prose"])
            self.assertNotIn("[/COMMUNITY", sub["prose_after"])
            self.assertNotIn("Qwen3.6", sub["prose"])
        # The first entry keeps its own prose only (template brackets are
        # cleaned in main(), not at the extract level).
        self.assertEqual(subs[0]["data"].get("model_name"), "[gpt-oss 20B]")

    def test_region_without_enough_keys_is_not_recovered(self):
        # A prose fragment between stray closers: zero canonical keys.
        cooked = (
            "[COMMUNITY-SUBMISSION]\nhardware: H\nmodel_name: A\n"
            "[/COMMUNITY-SUBMISSION]\n"
            "[/COMMUNITY-SUBMISSION]\n"
            "just some prose here\n"
            "[/COMMUNITY-SUBMISSION]\n")
        subs, out = self._extract(cooked)
        self.assertEqual(len(subs), 1)
        self.assertNotIn("missing opening", out)

    def test_region_not_starting_with_a_key_is_not_recovered(self):
        # Two canonical keys, but the region STARTS with prose — the
        # first-line guard refuses it (a block starts with a field).
        cooked = (
            "[COMMUNITY-SUBMISSION]\nhardware: H\nmodel_name: A\n"
            "[/COMMUNITY-SUBMISSION]\n"
            "[/COMMUNITY-SUBMISSION]\n"
            "prose first line here\n"
            "hardware: H1\n"
            "backend: B1\n"
            "[/COMMUNITY-SUBMISSION]\n")
        subs, out = self._extract(cooked)
        self.assertEqual(len(subs), 1)
        self.assertNotIn("missing opening", out)

    def test_wellformed_post_unchanged(self):
        cooked = (
            "[COMMUNITY-SUBMISSION]\nhardware: H\nmodel_name: A\n"
            "[/COMMUNITY-SUBMISSION]\n"
            "[COMMUNITY-SUBMISSION]\nhardware: H\nmodel_name: B\n"
            "[/COMMUNITY-SUBMISSION]\n")
        subs, out = self._extract(cooked)
        self.assertEqual(len(subs), 2)
        self.assertNotIn("missing opening", out)
        self.assertNotIn("malformed closing", out)

    def test_wave1a_post_not_double_recovered(self):
        # Post 61's shape: opening intact, closer malformed — Wave 1A's
        # FORWARD recovery consumes it; the backward pass must skip the
        # already-consumed closer (no duplicate block, no second warning).
        cooked = (
            "[COMMUNITY-SUBMISSION]\nhardware: H\nmodel_name: A\n"
            "[/COMMUNITY-SUBMISSION]\n"
            "[COMMUNITY-SUBMISSION]\nhardware: H\nmodel_name: B\n"
            "[/SUBMISSION-COMMUNITY]\n")
        subs, out = self._extract(cooked)
        self.assertEqual(len(subs), 2)
        self.assertIn("malformed closing tag", out)
        self.assertNotIn("missing opening", out)

    def test_quick_marker_recovered_as_quick(self):
        cooked = (
            "[COMMUNITY-SUBMISSION]\nhardware: H\nmodel_name: A\n"
            "[/COMMUNITY-SUBMISSION]\n"
            "[/QUICK-SUBMIT]\n"
            "hardware: H2\nmodel_name: B2\nquant_package: Q4_K_M\n"
            "[/QUICK-SUBMIT]\n")
        subs, out = self._extract(cooked)
        self.assertEqual(len(subs), 2)
        self.assertEqual(subs[1]["type"], "quick")
        self.assertEqual(subs[1]["data"].get("model_name"), "B2")
        self.assertIn("missing opening", out)

    def test_empty_region_before_stray_closer_skipped(self):
        # The stray closer at a block's head (post 42's first stray) has
        # an empty region before it — skipped silently; only the block's
        # real closer triggers the recovery.
        subs, out = self._extract(self.POST42_SHAPE)
        self.assertEqual(out.count("missing opening"), 1)


class TestDatasetStamp(unittest.TestCase):
    """P3-19 (audit B16 / BUG-19): the dataset stamp is DERIVED from the
    raw thread (the latest post updated_at), not the clock — a quiet week
    re-parses to a byte-identical dataset (the weekly bot's staged-diff
    gate sees nothing to commit)."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_latest_updated_at_wins(self):
        posts = [
            {"updated_at": "2026-11-02T19:37:25.157Z",
             "created_at": "2026-09-18T03:01:58.541Z"},
            {"updated_at": "2026-12-05T15:18:57.280Z",
             "created_at": "2026-12-05T15:18:57.280Z"},
            {"updated_at": "2026-11-30T00:00:00.000Z",
             "created_at": "2026-10-01T00:00:00.000Z"},
        ]
        self.assertEqual(
            self.parse._dataset_stamp(posts),
            "2026-12-05T15:18:57.280Z")

    def test_created_at_fallback_per_post(self):
        posts = [{"created_at": "2026-12-01T00:00:00.000Z"},
                 {"updated_at": "2026-11-01T00:00:00.000Z",
                  "created_at": "2026-01-01T00:00:00.000Z"}]
        self.assertEqual(
            self.parse._dataset_stamp(posts),
            "2026-12-01T00:00:00.000Z")

    def test_empty_thread_is_empty_stamp(self):
        self.assertEqual(self.parse._dataset_stamp([]), "")
        self.assertEqual(self.parse._dataset_stamp([{}]), "")

    def test_deterministic_across_calls(self):
        posts = [{"updated_at": "2026-12-05T15:18:57.280Z"}]
        self.assertEqual(self.parse._dataset_stamp(posts),
                         self.parse._dataset_stamp(posts))


if __name__ == "__main__":
    unittest.main()
