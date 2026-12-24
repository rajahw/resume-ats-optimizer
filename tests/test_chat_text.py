"""The Claude Chat upload check. All details here are made up."""

import base64
import json
import os
import re
import subprocess
import sys
import zipfile

import pytest

import helpers

m = helpers.load_odt_text()
SCRIPT = os.path.join(helpers.REPO, "chat", "scripts", "chat_text.py")
chat = helpers.load_module(SCRIPT, "chat_text")

VALUES = {"[Name]": "Grace Hopper", "[Email]": "grace@example.com",
          "[Phone]": "555-010-0199", "[City]": "Arlington", "[State]": "VA",
          "[Company1]": "Remington Rand", "[University]": "Vassar College",
          "[UniCity]": "Poughkeepsie", "[UniState]": "NY",
          "[Website]": "example.org/grace", "[ProjectRepo]": "https://example.org/repo"}

needs_soffice = pytest.mark.skipif(not m.find_soffice(), reason="LibreOffice missing")


def document(*paragraphs):
    body = "".join("<text:p>%s</text:p>" % p for p in paragraphs)
    return ('<?xml version="1.0" encoding="UTF-8"?><office:document-content %s>'
            "<office:body><office:text>%s</office:text></office:body>"
            "</office:document-content>" % (helpers.NS, body))


def form_lines(values=VALUES):
    return ["%s = %s" % (t, m.esc(v)) for t, v in values.items()]


def resume_plus(paragraph):
    return helpers.CONTENT.replace("</office:text>",
                                   "<text:p>%s</text:p></office:text>" % paragraph)


class Check:
    """Runs `check` the way Chat does, asserting every time that no value leaks."""

    def __init__(self, ws):
        self.ws = ws
        self.work = ws.path("work")

    def __call__(self, resume=helpers.CONTENT, form=None, styles=None):
        src = self.ws.odt("cv.odt", resume, styles)
        return self.run(src, self.ws.odt("form.odt", document(*(form or form_lines()))))

    def run(self, src, form):
        res = subprocess.run([sys.executable, SCRIPT, "check", src, form],
                             capture_output=True, text=True, env=self.ws.env(),
                             cwd=self.ws.tmp)
        self.out = res.stdout + res.stderr
        for value in VALUES.values():
            if len(value) > 3:
                assert value.lower() not in self.out.lower(), "a value was printed"
        return res

    def saved(self):
        return sorted(os.listdir(self.work)) if os.path.isdir(self.work) else []


@pytest.fixture
def check(ws):
    return Check(ws)


def stopped(check, res, words):
    assert res.returncode == 1, check.out
    assert "STOP" in check.out and words in check.out, check.out
    assert check.saved() == [], "a failed check left files behind"


class TestPass:
    def test_matching_files_pass_and_are_saved(self, check):
        assert check().returncode == 0, check.out
        assert "OK" in check.out
        assert check.saved() == ["check.json", "checked.odt", "details.dat"]
        assert chat.require_checked(check.work).endswith("checked.odt")

    def test_details_are_stored_encoded(self, check):
        check()
        with open(os.path.join(check.work, "details.dat"), "rb") as fh:
            raw = fh.read()
        assert b"Hopper" not in raw
        assert json.loads(base64.b64decode(raw)) == VALUES

    def test_blank_entry_means_not_on_the_resume(self, check):
        assert check(form=form_lines() + ["[Fax] ="]).returncode == 0, check.out

    def test_unused_entry_only_warns(self, check):
        assert check(form=form_lines() + ["[Company9] = Acme"]).returncode == 0
        assert "WARN" in check.out and "[Company9]" in check.out

    def test_link_to_a_real_address_warns(self, check):
        link = '<text:a xlink:href="https://social.example/in/someone">LinkedIn</text:a>'
        assert check(resume_plus(link)).returncode == 0, check.out
        assert "WARN" in check.out and "social.example" not in check.out

    def test_metadata_and_thumbnail_are_removed(self, ws):
        src, dst = ws.odt("a.odt"), ws.path("b.odt")
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("meta.xml", "<dc:creator>Grace Hopper</dc:creator>")
            z.writestr("Thumbnails/thumbnail.png", b"image")
        chat.write_clean(src, dst)
        with zipfile.ZipFile(dst) as z:
            assert z.namelist()[0] == "mimetype"
            assert "Thumbnails/thumbnail.png" not in z.namelist()
            assert b"Hopper" not in z.read("meta.xml")
        assert m.read_content(dst) == helpers.CONTENT


class TestLeftoverDetails:
    @pytest.mark.parametrize("text", [
        "Worked at Remington Rand again",
        "REMINGTON RAND",
        "Remington\u00a0Rand",
        "<text:span>Reming</text:span><text:span>ton Rand</text:span>",
    ])
    def test_value_still_in_the_text(self, check, text):
        stopped(check, check(resume_plus(text)), "[Company1]")

    def test_value_at_the_end_of_a_paragraph(self, check):
        """Joined paragraphs would read 'Remington RandNext'."""
        res = check(resume_plus("Remington Rand</text:p><text:p>Next"))
        stopped(check, res, "[Company1]")

    @pytest.mark.parametrize("form_mark", ["'", "&apos;", "\u2019"])
    @pytest.mark.parametrize("mark", ["'", "&apos;", "\u2019"])
    def test_any_apostrophe_matches(self, check, mark, form_mark):
        """LibreOffice saves ' as an entity; Word makes it curly."""
        form = form_lines() + ["[Company2] = O%sBrien Labs" % form_mark]
        res = check(resume_plus("O%sBrien Labs" % mark), form)
        stopped(check, res, "still in the resume for: [Company2]")

    def test_value_only_in_a_link_target(self, check):
        link = '<text:a xlink:href="https://www.example.org/grace/">[Website]</text:a>'
        stopped(check, check(resume_plus(link)), "link's address for: [Website]")

    @pytest.mark.parametrize("text", ["other@example.net", "(555) 010-0123",
                                      "5550100123", "+44 20 7946 0958"])
    def test_unlisted_email_or_phone(self, check, text):
        stopped(check, check(resume_plus(text)), "what looks like")
        assert text not in check.out

    def test_email_behind_a_link(self, check):
        link = '<text:a xlink:href="mailto:other%40example.net">[Email]</text:a>'
        stopped(check, check(resume_plus(link)), "A link in the resume")

    @pytest.mark.parametrize("text", ["June 2018 - 2020", "01.2018 - 08.2020",
                                      "Grew sales 1,200,000 to 3,400,000"])
    def test_dates_and_figures_are_not_phone_numbers(self, check, text):
        assert check(resume_plus(text)).returncode == 0, check.out

    def test_everyday_words_do_not_match_short_values(self, check):
        form = form_lines(dict(VALUES, **{"[State]": "OR", "[City]": "Reading"}))
        res = check(resume_plus("Taught reading or writing"), form)
        assert res.returncode == 0, check.out


class TestPlaceholders:
    def test_placeholder_without_an_entry(self, check):
        form = [f for f in form_lines() if not f.startswith("[Phone]")]
        stopped(check, check(form=form), "not in the details form: [Phone]")

    def test_placeholder_with_a_space(self, check):
        stopped(check, check(resume_plus("[Company 4]")), "Ctrl+F")

    def test_unreadable_placeholder_in_a_link(self, check):
        link = '<text:a xlink:href="https://%5BMy%20Site%5D">site</text:a>'
        stopped(check, check(resume_plus(link)), "Edit Hyperlink")

    def test_resume_without_placeholders(self, check):
        stopped(check, check(document("Plain text")), "no placeholders")


class TestForm:
    @pytest.mark.parametrize("line", [
        "Quux Industries = [Company4]", "[Quux] = [Company4]", "Quux Industries",
        "Company4 = Quux Industries", "[Company 4] = Quux Industries",
        "[Company4] = Quux [Company5] = Industries"])
    def test_unreadable_line_is_never_quoted(self, check, line):
        stopped(check, check(form=form_lines() + [line]), "details form has at least")
        assert "Quux" not in check.out

    def test_same_placeholder_with_two_values(self, check):
        res = check(form=form_lines() + ["[Company1] = Quux Industries"])
        stopped(check, res, "different values: [Company1]")

    def test_name_that_gives_away_its_value(self, check):
        res = check(form=form_lines() + ["[Quux_Industries] = Quux Industries"])
        stopped(check, res, "general names")
        assert "Quux" not in check.out

    def test_empty_form(self, check):
        stopped(check, check(form=[""]), "form is empty")


class TestFiles:
    def test_header_details(self, check):
        styles = helpers.styles_with("header", "<text:p>[Email]</text:p>")
        stopped(check, check(styles=styles), "page header or footer")

    @pytest.mark.parametrize("tag", ["text:tracked-changes", "office:annotation"])
    def test_tracked_changes_and_comments(self, check, tag):
        stopped(check, check(resume_plus("<%s></%s>" % (tag, tag))), "tracked changes")

    def test_missing_form(self, check, ws):
        stopped(check, check.run(ws.odt(), ws.path("nothing.docx")), "Upload both files")

    @pytest.mark.parametrize("ext", [".pdf", ".odt"])
    def test_unusable_file_does_not_print_its_name(self, check, ws, ext):
        with open(ws.path("Grace Hopper" + ext), "wb") as fh:
            fh.write(b"not a document")
        form = ws.odt("form.odt", document(*form_lines()))
        stopped(check, check.run(ws.path("Grace Hopper" + ext), form), "upload it again")

    @needs_soffice
    def test_docx_files_pass(self, check, ws, render_cache):
        paths = []
        for name, content in (("cv", helpers.CONTENT), ("form", document(*form_lines()))):
            made = m.soffice_convert(ws.odt(name + ".odt", content), "docx")
            assert made, "could not build the .docx fixture"
            paths.append(made)
        assert check.run(*paths).returncode == 0, check.out


class TestRecord:
    def test_unchecked_folder_is_refused(self, ws):
        with pytest.raises(chat.Stop):
            chat.require_checked(ws.path("work"))

    def test_swapped_file_is_refused(self, check):
        check()
        helpers.make_odt(os.path.join(check.work, "checked.odt"))
        with pytest.raises(chat.Stop):
            chat.require_checked(check.work)

    def test_failed_recheck_clears_an_earlier_pass(self, check):
        check()
        stopped(check, check(resume_plus("Remington Rand")), "[Company1]")


class TestInstructions:
    def test_the_upload_message_follows_the_checks_own_rules(self):
        """A user who copies the examples exactly must not be stopped for it."""
        with open(os.path.join(helpers.REPO, "chat", "SKILL.md"), encoding="utf-8") as fh:
            message = re.search(r"<!-- upload message -->(.*?)<!-- end upload message -->",
                                fh.read(), re.S).group(1)
        examples = [e for e in re.findall(r"`([^`]+)`", message) if "[" in e]
        lines = [e for e in examples if "=" in e]
        assert lines, "the message shows no example line for the details form"
        entries, conflicts, unreadable = chat.read_form(document(*lines))
        assert entries and not conflicts and not unreadable
        for token in set(examples) - set(lines):
            assert m.TOKEN_RE.fullmatch(token)
        for name in re.findall(r"`([^`]+\.\w+)`", message):
            assert name.endswith((".docx", ".odt"))
