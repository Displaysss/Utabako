import contextlib
import io
import re
import tempfile
import unittest
from pathlib import Path

from app.cli.main import main
from app.gui.theme import engine, lint, tokens
from app.gui.theme.color import BLACK, WHITE, Color, ColorError, contrast, ensure_contrast, parse, readable_on
from tests.helpers import TempHome

ROOT = Path(__file__).resolve().parents[1] / "app" / "gui"

QT_ROLES = {"Window", "WindowText", "Base", "AlternateBase", "Text", "Button", "ButtonText", "ToolTipBase", "ToolTipText", "PlaceholderText",
            "Highlight", "HighlightedText", "Link", "LinkVisited", "BrightText"}


class ColorTest(unittest.TestCase):
    def test_parse_the_forms_people_and_designs_use(self):
        self.assertEqual(parse("#34d9c8"), Color(52, 217, 200))
        self.assertEqual(parse("34D9C8"), Color(52, 217, 200))
        self.assertEqual(parse("#fff"), WHITE)
        self.assertEqual(parse(" rgb(1, 2, 3) "), Color(1, 2, 3))
        self.assertEqual(parse("rgba(20,27,48,.58)"), Color(20, 27, 48, 0.58))
        self.assertEqual(parse("rgba(20,27,48,58%)"), Color(20, 27, 48, 0.58))
        self.assertAlmostEqual(parse("#11223380").a, 128 / 255)
        self.assertIs(parse(WHITE), WHITE)

    def test_bad_colours_say_so(self):
        for text in ("", "red", "#12", "#12345", "rgba(1,2)", "rgba(300,0,0,1)", "rgba(1,2,x,1)", "rgba(1,2,3,4,5)", "rgba(1,2,3,2)"):
            with self.assertRaises(ColorError, msg=text):
                parse(text)

    def test_a_colour_cannot_be_out_of_range(self):
        with self.assertRaises(ColorError):
            Color(256, 0, 0)
        with self.assertRaises(ColorError):
            Color(0, 0, 0, 1.5)

    def test_qss_text_is_what_qt_reads(self):
        self.assertEqual(parse("#A9B3CF").qss(), "#a9b3cf")
        self.assertEqual(Color(20, 27, 48, 0.58).qss(), "rgba(20, 27, 48, 148)")
        self.assertEqual(Color(0, 0, 0, 0).qss(), "rgba(0, 0, 0, 0)")
        self.assertEqual(Color(1, 2, 3, 1.0).qss(), "#010203")
        self.assertEqual(Color(1, 2, 3, 0.4).hex, "#010203")

    def test_over_and_mix(self):
        self.assertEqual(Color(255, 255, 255, 0.5).over(BLACK), Color(128, 128, 128))
        self.assertEqual(WHITE.over(BLACK), WHITE)
        with self.assertRaises(ColorError):
            WHITE.over(Color(0, 0, 0, 0.5))
        self.assertEqual(BLACK.mix(WHITE, 0), BLACK)
        self.assertEqual(BLACK.mix(WHITE, 1), WHITE)
        self.assertEqual(BLACK.mix(WHITE, 0.5), Color(128, 128, 128))
        self.assertEqual(Color(10, 10, 10, 0.1).mix(Color(10, 10, 10, 0.9), 0.5).a, 0.5)

    def test_contrast_matches_the_wcag_examples(self):
        self.assertAlmostEqual(contrast(BLACK, WHITE), 21.0)
        self.assertAlmostEqual(contrast(WHITE, WHITE), 1.0)
        self.assertAlmostEqual(contrast(parse("#767676"), WHITE), 4.54, places=2)
        self.assertAlmostEqual(contrast(BLACK, WHITE), contrast(WHITE, BLACK))

    def test_translucent_text_is_judged_as_painted(self):
        self.assertLess(contrast(Color(255, 255, 255, 0.3), BLACK), contrast(WHITE, BLACK))

    def test_ensure_contrast_keeps_what_is_already_readable(self):
        self.assertEqual(ensure_contrast(BLACK, WHITE, 4.5), BLACK)

    def test_ensure_contrast_darkens_on_light_and_lightens_on_dark(self):
        teal = parse("#34d9c8")
        light_panel, dark_panel = parse("#f6fafb"), parse("#101628")
        darker = ensure_contrast(teal, light_panel, 4.5)
        self.assertGreaterEqual(contrast(darker, light_panel), 4.5)
        self.assertLess(darker.lightness, teal.lightness)
        navy = parse("#1a2a6c")
        lighter = ensure_contrast(navy, dark_panel, 4.5)
        self.assertGreaterEqual(contrast(lighter, dark_panel), 4.5)
        self.assertGreater(lighter.lightness, navy.lightness)

    def test_ensure_contrast_stops_just_in_time_and_keeps_the_hue(self):
        teal, panel = parse("#34d9c8"), parse("#f6fafb")
        got = ensure_contrast(teal, panel, 4.5)
        self.assertLess(contrast(got, panel), 4.8)
        self.assertAlmostEqual(self._hue(got), self._hue(teal), delta=0.02)

    @staticmethod
    def _hue(c: Color) -> float:
        import colorsys

        return colorsys.rgb_to_hls(c.r / 255, c.g / 255, c.b / 255)[0]

    def test_ensure_contrast_ends_even_when_it_cannot_be_reached(self):
        grey = parse("#808080")
        self.assertIn(ensure_contrast(grey, grey, 22.0), (BLACK, WHITE))

    def test_readable_on_picks_the_clearer_text(self):
        self.assertEqual(readable_on(parse("#34d9c8"), WHITE, BLACK), BLACK)
        self.assertEqual(readable_on(parse("#0b3d91"), WHITE, BLACK), WHITE)
        self.assertEqual(readable_on(parse("#808080"), BLACK, BLACK.with_lightness(0.0)), BLACK)

    def test_lightness_change_keeps_the_hue(self):
        c = parse("#ff78aa")
        self.assertAlmostEqual(self._hue(c.with_lightness(0.3)), self._hue(c), delta=0.02)
        self.assertEqual(c.with_lightness(0.0), BLACK)
        self.assertEqual(c.with_lightness(1.0), WHITE)


class SpecTest(unittest.TestCase):
    def test_defaults_are_the_design(self):
        s = tokens.ThemeSpec().normalized()
        self.assertEqual((s.mode, s.accent, s.radius, s.density, s.font_px), ("dark", "#34d9c8", 18, "comfortable", 14))
        self.assertIsNone(s.panel_opacity)

    def test_out_of_range_values_come_back_into_range(self):
        s = tokens.ThemeSpec(mode="neon", accent="nonsense", panel_opacity=7, radius=99, density="huge", font_px=3).normalized()
        self.assertEqual((s.mode, s.accent, s.panel_opacity, s.radius, s.density, s.font_px), ("dark", "#34d9c8", 1.0, 28, "comfortable", 11))
        s = tokens.ThemeSpec(panel_opacity=-1, radius=-4, font_px=99).normalized()
        self.assertEqual((s.panel_opacity, s.radius, s.font_px), (0.25, 0, 20))

    def test_accent_is_stored_as_plain_hex(self):
        self.assertEqual(tokens.ThemeSpec(accent="FF78AA").normalized().accent, "#ff78aa")
        self.assertEqual(tokens.ThemeSpec(accent="rgba(255,120,170,.4)").normalized().accent, "#ff78aa")

    def test_font_names_that_could_break_a_style_sheet_are_dropped(self):
        s = tokens.ThemeSpec(font_body=('Fine Font', 'Evil";}', "a;b"), font_heading=("Bad{", "Space Grotesk")).normalized()
        self.assertEqual(s.font_body, ("Fine Font",))
        self.assertEqual(s.font_heading, ("Space Grotesk",))
        self.assertEqual(tokens.ThemeSpec(font_body=("x;",)).normalized().font_body, tokens.FONT_BODY)


class TokensTest(unittest.TestCase):
    def test_dark_values_are_read_off_the_design(self):
        k = tokens.build_theme().colors
        self.assertEqual((k["window"].hex, k["text"].hex, k["muted"].hex), ("#0a0f1e", "#eef2ff", "#a9b3cf"))
        self.assertEqual(k["panel"].qss(), "rgba(20, 27, 48, 148)")
        self.assertEqual(k["accent"].hex, "#34d9c8")
        self.assertEqual(k["accent_soft"].qss(), "rgba(52, 217, 200, 41)")
        self.assertEqual(k["control"].qss(), "rgba(255, 255, 255, 20)")

    def test_light_values_are_read_off_the_design(self):
        k = tokens.build_theme(tokens.ThemeSpec(mode="light")).colors
        self.assertEqual((k["window"].hex, k["text"].hex, k["muted"].hex), ("#e9f2f6", "#14202b", "#465766"))
        self.assertEqual(k["panel"].qss(), "rgba(255, 255, 255, 153)")
        self.assertEqual(k["accent_text"], WHITE)

    def test_light_teal_is_the_deep_teal_of_the_design(self):
        light = tokens.build_theme(tokens.ThemeSpec(mode="light")).colors["accent"]
        design = parse("#0b8279")
        self.assertLess(sum(abs(a - b) for a, b in zip(light.rgb, design.rgb)), 40)
        self.assertGreaterEqual(contrast(light, tokens.build_theme(tokens.ThemeSpec(mode="light")).colors["panel_solid"]), 4.5)

    def test_dark_text_on_the_accent_is_a_very_dark_shade_of_it(self):
        t = tokens.build_theme().colors["accent_text"]
        self.assertLess(t.lightness, 0.1)
        self.assertLess(sum(abs(a - b) for a, b in zip(t.rgb, parse("#04201d").rgb)), 20)

    def test_every_mode_accent_and_density_keeps_its_contrast_promises(self):
        for mode in tokens.MODES:
            for name, accent in tokens.ACCENTS.items():
                for density in tokens.DENSITIES:
                    t = tokens.build_theme(tokens.ThemeSpec(mode=mode, accent=accent, density=density))
                    for what, ratio, need in tokens.contrast_table(t):
                        self.assertGreaterEqual(ratio, need, f"{mode} {name}: {what} is {ratio:.2f}:1")

    def test_awkward_accents_and_opacities_still_read(self):
        for mode in tokens.MODES:
            for accent in ("#ffffff", "#000000", "#808080", "#ff0000", "#123456", "#fefe00", "#00ff00"):
                for opacity in (None, 0.25, 1.0):
                    t = tokens.build_theme(tokens.ThemeSpec(mode=mode, accent=accent, panel_opacity=opacity))
                    for what, ratio, need in tokens.contrast_table(t):
                        self.assertGreaterEqual(ratio, need, f"{mode} {accent} opacity {opacity}: {what} is {ratio:.2f}:1")

    def test_hover_and_pressed_never_read_worse_than_the_button(self):
        for mode in tokens.MODES:
            for accent in tokens.ACCENTS.values():
                k = tokens.build_theme(tokens.ThemeSpec(mode=mode, accent=accent)).colors
                base = contrast(k["accent_text"], k["accent"])
                self.assertGreaterEqual(contrast(k["accent_text"], k["accent_hover"]), base - 1e-9)
                self.assertGreaterEqual(contrast(k["accent_text"], k["accent_pressed"]), base - 1e-9)

    def test_panel_opacity_changes_the_glass_only(self):
        a = tokens.build_theme(tokens.ThemeSpec(panel_opacity=0.3)).colors
        b = tokens.build_theme(tokens.ThemeSpec(panel_opacity=0.9)).colors
        self.assertAlmostEqual(a["panel"].a, 0.3)
        self.assertAlmostEqual(b["panel"].a, 0.9)
        self.assertEqual(a["text"], b["text"])
        self.assertNotEqual(a["panel_solid"], b["panel_solid"])

    def test_metrics_follow_the_radius_and_the_density(self):
        v = tokens.build_theme(tokens.ThemeSpec(radius=18)).variables
        self.assertEqual((v["radius_panel"], v["radius_control"], v["radius_small"]), ("18", "12", "9"))
        v = tokens.build_theme(tokens.ThemeSpec(radius=0)).variables
        self.assertEqual((v["radius_panel"], v["radius_control"], v["radius_small"]), ("0", "0", "0"))
        comfortable = tokens.build_theme().variables
        compact = tokens.build_theme(tokens.ThemeSpec(density="compact")).variables
        self.assertEqual((comfortable["h_button"], comfortable["h_nav"]), ("42", "42"))
        for key in ("h_button", "h_input", "h_nav", "h_seg"):
            self.assertLess(int(compact[key]), int(comfortable[key]), key)

    def test_font_sizes_scale_with_the_base_size(self):
        v = tokens.build_theme().variables
        self.assertEqual((v["font_px_h1"], v["font_px_title"], v["font_px_small"]), ("22", "20", "12"))
        big = tokens.build_theme(tokens.ThemeSpec(font_px=18))
        self.assertGreater(int(big.variables["font_px_h1"]), 22)
        self.assertEqual(big.base_px, 18)

    def test_fonts_are_picked_from_what_is_installed(self):
        installed = ["segoe ui", "Noto Sans JP", "Space Grotesk", "Comic Sans"]
        t = tokens.build_theme(installed_fonts=installed)
        self.assertEqual(t.families, ("segoe ui", "Noto Sans JP"))
        self.assertEqual(t.variables["heading_font_rule"], 'font-family: "Space Grotesk";')
        none = tokens.build_theme(installed_fonts=[])
        self.assertEqual((none.families, none.variables["heading_font_rule"]), ((), ""))
        unknown = tokens.build_theme()
        self.assertEqual((unknown.families, unknown.variables["heading_font_rule"]), ((), ""))
        self.assertEqual(tokens.pick_families(["A", "b"], None), ())

    def test_palette_names_are_qt_roles_and_cover_the_basics(self):
        t = tokens.build_theme()
        self.assertTrue(set(t.palette) <= QT_ROLES, set(t.palette) - QT_ROLES)
        self.assertTrue({"Window", "WindowText", "Base", "Text", "Button", "ButtonText", "Highlight", "HighlightedText"} <= set(t.palette))
        self.assertTrue(set(t.palette_disabled) <= QT_ROLES)
        self.assertTrue(all(c.opaque for c in t.palette.values()), "palette colours are solid; the translucent ones live in the style sheet")

    def test_disabled_text_is_dimmer_than_normal_text(self):
        t = tokens.build_theme()
        self.assertLess(contrast(t.palette_disabled["Text"], t.colors["panel_solid"]), contrast(t.palette["Text"], t.colors["panel_solid"]))

    def test_variables_are_text_without_placeholders(self):
        for mode in tokens.MODES:
            for v in tokens.build_theme(tokens.ThemeSpec(mode=mode)).variables.values():
                self.assertIsInstance(v, str)
                self.assertNotIn("{", v.replace('"', ""))

    def test_building_is_deterministic(self):
        self.assertEqual(tokens.build_theme(tokens.ThemeSpec(mode="light", accent="#ff78aa")).variables,
                         tokens.build_theme(tokens.ThemeSpec(mode="light", accent="#ff78aa")).variables)


class EngineTest(unittest.TestCase):
    def test_placeholders_are_found(self):
        self.assertEqual(engine.placeholders("a {{x}} b {{ y_2 }} {z} {{Bad}} {{9a}}"), {"x", "y_2"})

    def test_render_fills_every_placeholder(self):
        self.assertEqual(engine.render("a {{x}} b {{ y }} {{x}}", {"x": "1", "y": "2", "unused": "3"}), "a 1 b 2 1")

    def test_a_missing_value_is_an_error_naming_all_of_them(self):
        with self.assertRaises(engine.ThemeError) as cm:
            engine.render("{{b}} {{a}} {{c}}", {"c": "1"})
        self.assertIn("a, b", str(cm.exception))
        self.assertNotIn("c,", str(cm.exception))

    def test_a_value_cannot_carry_a_placeholder(self):
        with self.assertRaises(engine.ThemeError):
            engine.render("{{a}}", {"a": "{{b}}", "b": "x"})

    def test_single_braces_and_css_are_left_alone(self):
        css = "QLabel { color: {{c}}; }"
        self.assertEqual(engine.render(css, {"c": "#fff"}), "QLabel { color: #fff; }")

    def test_the_shipped_template_and_the_tokens_fit_exactly(self):
        asked = engine.placeholders(engine.load_template())
        given = set(tokens.build_theme().variables)
        self.assertEqual(asked - given, set(), "the template asks for values tokens.py does not make")
        self.assertEqual(given - asked, set(), "tokens.py makes values nothing uses (dead tokens)")

    def test_stylesheet_renders_the_shipped_template(self):
        theme = tokens.build_theme()
        self.assertEqual(engine.stylesheet(theme), engine.render(engine.load_template(), theme.variables))
        self.assertNotIn("{{", engine.stylesheet(theme))
        self.assertIn("#0a0f1e", engine.stylesheet(theme))

    def test_another_template_can_be_given(self):
        self.assertEqual(engine.stylesheet(tokens.build_theme(), "QLabel { color: {{text}}; }"), "QLabel { color: #eef2ff; }")

    def test_template_file_can_be_read_from_another_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "mine.qss"
            p.write_text("QLabel { color: {{muted}}; }", encoding="utf-8")
            self.assertEqual(engine.load_template(p), "QLabel { color: {{muted}}; }")

    def test_every_look_renders_to_a_clean_sheet(self):
        for mode in tokens.MODES:
            for density in tokens.DENSITIES:
                for accent in list(tokens.ACCENTS.values()) + ["#ffffff", "#000000"]:
                    for radius in (0, 18, 28):
                        spec = tokens.ThemeSpec(mode=mode, accent=accent, density=density, radius=radius, panel_opacity=0.5)
                        for fonts in (None, ["Space Grotesk", "Inter"]):
                            sheet = engine.stylesheet(tokens.build_theme(spec, installed_fonts=fonts))
                            self.assertEqual(lint.lint(sheet), [], f"{mode} {accent} {density} r{radius}")

    def test_modes_differ_only_where_they_should(self):
        dark = engine.stylesheet(tokens.build_theme())
        light = engine.stylesheet(tokens.build_theme(tokens.ThemeSpec(mode="light")))
        self.assertNotEqual(dark, light)
        self.assertEqual(len(re.findall(r"\{", dark)), len(re.findall(r"\{", light)))


class LintTest(unittest.TestCase):
    GOOD = """
    /* a comment with { braces } and {{placeholder-like}} text is ignored */
    QPushButton#navButton:hover { background: rgba(20, 32, 43, 15); border: 1px solid #14202b; padding: 0 12px; font-weight: 600; }
    QScrollBar::handle:vertical:hover, QLabel[role="muted"] { color: #fff; margin: 0; }
    QStatusBar QLabel#statusLabel { min-height: 6px; }
    """

    def test_a_good_sheet_passes(self):
        self.assertEqual(lint.lint(self.GOOD.replace("{{placeholder-like}}", "")), [])

    def _one(self, sheet: str, *needles: str):
        problems = lint.lint(sheet)
        self.assertTrue(problems, f"expected a problem in {sheet!r}")
        text = " | ".join(problems)
        for needle in needles:
            self.assertIn(needle, text)

    def test_unknown_widget_property_state_and_subcontrol(self):
        self._one("QPushbutton { color: #fff; }", "unknown widget")
        self._one("QLabel { colr: #fff; }", "unknown property")
        self._one("QLabel:hoverr { color: #fff; }", "unknown state")
        self._one("QMenu::itemm { color: #fff; }", "unknown sub-control")
        self._one("QLabel#9bad { color: #fff; }", "object name")

    def test_colours_must_be_written_the_way_qt_reads_them(self):
        self._one("QLabel { color: rgba(0, 0, 0, .5); }", "whole numbers")
        self._one("QLabel { color: rgba(0, 0, 0); }", "4 whole numbers")
        self._one("QLabel { color: rgba(0, 0, 0, 300); }", "whole numbers")
        self._one("QLabel { color: #12345678; }", "8-digit")
        self._one("QLabel { color: #12; }", "must be #rgb")

    def test_lengths_are_px_only(self):
        self._one("QLabel { padding: 4em; }", "unit 'em'")
        self._one("QLabel { padding: 4pt; }", "unit 'pt'")
        self._one("QLabel { margin: 4; }", "no unit")
        self.assertEqual(lint.lint("QLabel { margin: 0; font-weight: 700; padding: 0 4px; }"), [])

    def test_structure_problems(self):
        self._one("QLabel { color: #fff;", "braces")
        self._one("QLabel { color: #fff; } stray text", "outside any rule")
        self._one("QLabel { color #fff; }", "without a colon")
        self._one("QLabel { color: ; }", "no value")
        self._one("QLabel { color: {{x}}; }", "unfilled")
        self._one("QLabel { QPushButton { color: #fff; } }", "outside any rule")
        self._one(", QLabel { color: #fff; }", "empty selector")

    def test_attribute_selectors_need_quotes(self):
        self._one("QFrame[panel=true] { color: #fff; }", "attribute")
        self.assertEqual(lint.lint('QFrame[panel="true"] { color: #fff; }'), [])


class ContractTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.template = engine.load_template()
        cls.code = {p: p.read_text(encoding="utf-8") for p in ROOT.rglob("*.py")}
        cls.object_names = set()
        for text in cls.code.values():
            cls.object_names.update(re.findall(r'setObjectName\("([A-Za-z_]\w*)"\)', text))

    def test_every_rule_for_an_object_name_has_a_widget(self):
        in_template = set(re.findall(r"#([A-Za-z_]\w*)", re.sub(r"/\*.*?\*/", "", self.template, flags=re.DOTALL)))
        self.assertEqual(in_template - self.object_names, set(), "rules for names no widget sets")

    def test_the_named_widgets_that_should_look_designed_have_rules(self):
        wanted = {"mainWindow", "sidebar", "appTitle", "navButton", "queueSummary", "segmented", "pageHeading", "statusLabel"}
        in_template = set(re.findall(r"#([A-Za-z_]\w*)", self.template))
        self.assertEqual(wanted - in_template, set())
        self.assertEqual(wanted - self.object_names, set())

    def test_properties_the_code_sets_are_known_to_the_template(self):
        used = set()
        for text in self.code.values():
            used.update(re.findall(r'setProperty\("(\w+)",\s*([^)]+)\)', text))
        for name, value in used:
            value = value.strip().strip('"')
            self.assertIn(f'[{name}="{str(value).lower() if value in ("True", "False") else value}"]', self.template, f"{name}={value}")

    def test_pages_do_not_style_themselves(self):
        for path, text in self.code.items():
            if path.name != "manager.py":
                self.assertNotIn("setStyleSheet", text, f"{path.name}: looks belong in template.qss")
                self.assertNotIn("setPointSize", text, f"{path.name}: sizes belong in template.qss")


class CliTest(TempHome):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_check_passes_and_covers_every_look(self):
        code, out, _ = self.run_cli("theme", "check")
        self.assertEqual(code, 0, out)
        self.assertIn("theme check: all good", out)
        self.assertEqual(out.count("[ OK ]"), 2 * (len(tokens.ACCENTS) + len(tokens.DENSITIES)) + 4 + 4)
        self.assertNotIn("FAIL", out)

    def test_render_prints_a_sheet(self):
        code, out, err = self.run_cli("theme", "render", "--mode", "light", "--accent", "#ff78aa", "--radius", "8", "--fonts", "Space Grotesk")
        self.assertEqual(code, 0, err)
        self.assertIn("#e9f2f6", out)
        self.assertIn("border-radius: 8px", out)
        self.assertIn('font-family: "Space Grotesk";', out)
        self.assertEqual(lint.lint(out), [])

    def test_render_can_write_a_file(self):
        path = Path(self.home) / "t.qss"
        code, out, _ = self.run_cli("theme", "render", "--out", str(path))
        self.assertEqual(code, 0)
        self.assertIn("written to", out)
        self.assertIn("#0a0f1e", path.read_text(encoding="utf-8"))

    def test_render_with_a_bad_accent_falls_back_instead_of_failing(self):
        code, out, _ = self.run_cli("theme", "render", "--accent", "nonsense")
        self.assertEqual(code, 0)
        self.assertIn("#34d9c8", out)


if __name__ == "__main__":
    unittest.main()
