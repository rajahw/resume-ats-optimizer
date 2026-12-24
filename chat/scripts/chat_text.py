#!/usr/bin/env python3
"""Claude Chat commands for resume-ats-optimizer.

  check   verify an uploaded resume and details form before Claude reads either

The user redacts their own resume, putting [Company1]-style placeholders where
personal details were, and lists what each one stands for in a details form:

    [Company1] = Company Name

Claude reads everything this script prints, so it prints placeholder names,
never a value, an uploaded file's name, or the text of a line it cannot read.

Shared behavior lives in odt_text.py. Only what is specific to Chat goes here.
"""

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import unicodedata
import urllib.parse
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
# The released ZIP puts odt_text.py beside this file; the repo keeps it in the
# Claude Code skill.
for _folder in (HERE, os.path.join(HERE, "..", "..", ".claude", "skills",
                                   "resume-ats-optimizer", "scripts")):
    if os.path.exists(os.path.join(_folder, "odt_text.py")):
        sys.path.insert(0, _folder)
        break
import odt_text as core  # noqa: E402

WORK_DIR = "work"
CHECKED, DETAILS, RECORD = "checked.odt", "details.dat", "check.json"

ENTRY_RE = re.compile(r"(%s)\s*=\s*(.*)" % core.TOKEN_RE.pattern)
PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\d)"
    r"|\+\d[\d ().-]{7,}\d")
URL_PREFIX_RE = re.compile(r"^(?:https?://)?(?:www\.)?", re.I)

EMPTY_META = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<office:document-meta'
    ' xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
    ' office:version="1.2"><office:meta/></office:document-meta>')


class Stop(Exception):
    """A problem to show the user. The message must be safe for Claude to read."""


# ---------------------------------------------------------------- reading

def plain(text):
    """Text with the differences Word introduces on its own removed: curly
    quotes, long dashes, and non-breaking spaces."""
    text = unicodedata.normalize("NFKC", text)
    text = re.sub("[\u2018\u2019]", "'", text)
    text = re.sub("[\u201c\u201d]", '"', text)
    text = re.sub("[\u2010-\u2015]", "-", text)
    return re.sub(r"[^\S\n]+", " ", text)


def body_text(content):
    """Body text with one line per paragraph. strip_tags alone joins the end of
    one paragraph to the start of the next, which hides a value at the join."""
    body = content[content.find("<office:body>"):]
    body = re.sub(r"</text:(?:p|h)>|<text:(?:p|h)\b[^>]*/>|<text:line-break/>",
                  "\n", body)
    return core.plain(core.strip_tags(body))


def link_targets(content):
    body = content[content.find("<office:body>"):]
    # A picture stored inside the document is also an xlink:href.
    body = re.sub(r"<draw:image\b[^>]*>", "", body)
    return [urllib.parse.unquote(core.plain(core.unesc(h))) for h in core.HREF_RE.findall(body)]


def open_as_odt(path, label, folder):
    """Path to an .odt version of an upload, inside folder."""
    ext = os.path.splitext(path)[1].lower()
    if not os.path.isfile(path):
        raise Stop("The %s was not found. Upload both files: the redacted resume "
                   "and the details form." % label)
    if ext not in (".docx", ".odt"):
        raise Stop("The %s must be a .docx or .odt file. In Word or Google Docs, "
                   "save or download it as .docx and upload it again." % label)
    # A neutral name, since the upload's own name may be the user's.
    staged = os.path.join(folder, label.replace(" ", "-") + ext)
    shutil.copy(path, staged)
    if ext == ".docx":
        if not core.find_soffice():
            raise Stop("LibreOffice is not available here, so .docx files cannot "
                       "be opened.")
        converted = core.soffice_convert(staged, "odt")
        if not converted:
            raise Stop("The %s could not be opened. If it has a password, remove "
                       "it, save, and upload it again." % label)
        staged = os.path.splitext(staged)[0] + ".odt"
        try:
            shutil.move(converted, staged)
        finally:
            shutil.rmtree(os.path.dirname(converted), ignore_errors=True)
    try:
        core.read_content(staged)
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, RuntimeError):
        raise Stop("The %s could not be opened. Save it again as .docx and upload "
                   "it again." % label) from None
    return staged


def has_edit_history(content):
    """Tracked changes and comments keep deleted text and the author's name."""
    return "<text:tracked-changes" in content or "<office:annotation" in content


def read_form(content):
    """({placeholder: value}, conflicting placeholders, any unreadable line?)"""
    entries, conflicts, unreadable = {}, set(), False
    for line in body_text(content).split("\n"):
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        match = ENTRY_RE.fullmatch(line)
        # A bracket in the value means a backwards line or two on one line.
        if not match or re.search(r"[\[\]]", match.group(2)):
            unreadable = True
            continue
        token, value = match.groups()
        if not value:
            continue  # left blank: not on this resume
        if entries.setdefault(token, value) != value:
            conflicts.add(token)
    return entries, conflicts, unreadable


# ---------------------------------------------------------------- checking

def value_present(value, text):
    """Is a form value still readable in text (already through plain())?

    A single ordinary word is matched as typed or in capitals only: ignoring
    case, the state OR or the city Reading would match everyday words.
    """
    value = plain(value).strip()
    if re.search(r"[/@.]", value):
        value = URL_PREFIX_RE.sub("", value).rstrip("/") or value
    pattern = r"(?<!\w)%s(?!\w)"
    if re.search(r"[\s/@.]", value):
        return bool(re.search(pattern % re.escape(value), text, re.I))
    return any(re.search(pattern % re.escape(v), text)
               for v in {value, value.upper()})


def names_its_value(token, value):
    """[Acme_Corp] = Acme Corp gives the value away wherever the name appears."""
    def squash(s):
        return re.sub(r"[\W_]", "", s).lower()
    return len(squash(value)) > core.SHORT_VALUE_CHARS and squash(value) in squash(token)


def find_problems(resume, form):
    """(problems, warnings, entries) for two content.xml strings."""
    problems, warnings = [], []
    entries, conflicts, unreadable = read_form(form)

    for label, content in (("resume", resume), ("details form", form)):
        if has_edit_history(content):
            problems.append(
                "The %s has tracked changes or comments, which can keep deleted "
                "text and your name. In Word: Review > Accept All Changes and Stop "
                "Tracking, then Review > Delete All Comments." % label)

    if unreadable:
        problems.append(
            "The details form has at least one line that can't be read. Each line "
            "must look like [Company1] = Company Name, with the placeholder first. "
            "Press Ctrl+F and search for [ to check each one.")
    elif not entries:
        problems.append("The details form is empty. Add one line per detail, like "
                        "[Company1] = Company Name.")

    # From here on, a name that contains its value is never printed.
    revealing = {t for t, v in entries.items() if names_its_value(t, v)}
    if revealing:
        problems.append("At least one placeholder name contains the detail it "
                        "stands for. Use general names, like [Company1], in both "
                        "files.")

    def names(tokens):
        return ", ".join(sorted(set(tokens) - revealing))

    if names(conflicts):
        problems.append("Listed more than once in the details form with different "
                        "values: %s. Give each its own name, like [Company1] and "
                        "[Company2]." % names(conflicts))

    text, link_text = body_text(resume), "\n".join(link_targets(resume))
    used = set(core.TOKEN_RE.findall(text + "\n" + link_text))
    text = plain(core.TOKEN_RE.sub(" ", text))
    link_text = plain(core.TOKEN_RE.sub(" ", link_text))

    if not used:
        problems.append("The resume has no placeholders. Replace each personal "
                        "detail with one, like [Name], and list it in the details "
                        "form.")
    if re.search(r"[\[\]]", text):
        problems.append(
            "The resume has at least one placeholder that can't be read. Names can "
            "use letters, numbers, - and _, but no spaces: [Company4], not "
            "[Company 4]. Press Ctrl+F and search for [ to check each one.")
    if re.search(r"[\[\]]", link_text):
        problems.append("A link in the resume has a placeholder in its address that "
                        "can't be read. Ctrl+F won't find it: right-click each link "
                        "and choose Edit Hyperlink.")
    if names(used - set(entries)):
        problems.append("In the resume but not in the details form: %s. Add a line "
                        "for each, spelled the same way."
                        % names(used - set(entries)))

    in_text = {t for t, v in entries.items() if value_present(v, text)}
    in_links = {t for t, v in entries.items() if value_present(v, link_text)} - in_text
    if names(in_text):
        problems.append("The real detail is still in the resume for: %s. Search for "
                        "each one and replace every copy." % names(in_text))
    if names(in_links):
        problems.append("The real detail is still in a link's address for: %s. "
                        "Right-click the link and remove or edit it."
                        % names(in_links))
    for kind, rx in (("an email address", core.EMAIL_RE), ("a phone number", PHONE_RE)):
        if rx.search(text):
            problems.append("The resume still has what looks like %s." % kind)
        if rx.search(link_text):
            problems.append("A link in the resume still has what looks like %s in "
                            "its address. Right-click the link and remove or edit "
                            "it." % kind)

    if names(set(entries) - used):
        warnings.append("In the details form but not used in the resume: %s. Check "
                        "for a typo." % names(set(entries) - used))
    if any(not core.TOKEN_RE.search(link) for link in link_targets(resume)):
        warnings.append("The resume has at least one link to a real address. If a "
                        "link leads to a personal page, such as LinkedIn, remove it "
                        "or use a placeholder.")
    return problems, warnings, entries


# ---------------------------------------------------------------- saving

def write_clean(src, dst):
    """Copy an .odt without its author metadata or first-page thumbnail."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for info in sorted(zin.infolist(), key=lambda i: i.filename != "mimetype"):
            name, data = info.filename, zin.read(info.filename)
            if name.startswith("Thumbnails/"):
                continue
            if name == "meta.xml":
                data = EMPTY_META.encode("utf-8")
            elif name == "META-INF/manifest.xml":
                data = re.sub(rb'<manifest:file-entry\b[^>]*"Thumbnails/[^>]*/>', b"",
                              data)
            zout.writestr(name, data, zipfile.ZIP_STORED if name == "mimetype"
                          else zipfile.ZIP_DEFLATED)


def file_hash(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def save_checked(odt, entries, work):
    os.makedirs(work, exist_ok=True)
    checked, details = os.path.join(work, CHECKED), os.path.join(work, DETAILS)
    write_clean(odt, checked)
    # Encoded so a stray look at the file shows no real detail. Not encryption.
    with open(details, "wb") as fh:
        fh.write(base64.b64encode(json.dumps(entries).encode("utf-8")))
    # Written last: without it, nothing else in the folder counts as checked.
    with open(os.path.join(work, RECORD), "w", encoding="utf-8") as fh:
        json.dump({CHECKED: file_hash(checked), DETAILS: file_hash(details)}, fh)


def discard_checked(work):
    """Remove an earlier result, record first."""
    for name in (RECORD, DETAILS, CHECKED):
        path = os.path.join(work, name)
        if os.path.exists(path):
            os.remove(path)


def require_checked(work):
    """Path to the checked resume. Every command after `check` starts here."""
    try:
        with open(os.path.join(work, RECORD), encoding="utf-8") as fh:
            record = json.load(fh)
        ok = all(file_hash(os.path.join(work, name)) == record[name]
                 for name in (CHECKED, DETAILS))
    except (OSError, ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        raise Stop("This resume has not passed the upload check. Run check first.")
    return os.path.join(work, CHECKED)


# ---------------------------------------------------------------- entry

def cmd_check(args):
    discard_checked(args.work)
    with tempfile.TemporaryDirectory() as folder:
        opened, problems, warnings, entries = {}, [], [], {}
        for label, path in (("resume", args.resume), ("details form", args.form)):
            try:
                opened[label] = open_as_odt(path, label, folder)
            except Stop as e:
                problems.append(str(e))

        resume = opened.get("resume")
        if resume and core.has_header_details(resume):
            problems.append("The resume has text in its page header or footer. Move "
                            "it into the main page, replacing personal details with "
                            "placeholders, then empty the header and footer.")
        if len(opened) == 2:
            found, warnings, entries = find_problems(
                core.read_content(resume), core.read_content(opened["details form"]))
            problems += found
        if not problems:
            save_checked(resume, entries, args.work)

    for p in problems:
        print("STOP: %s" % p)
    for w in warnings:
        print("WARN: %s" % w)
    if problems:
        print("\nNot ready. Fix the items marked STOP, save, and upload both files "
              "again.")
        return 1
    print("\nOK - every check passed. Details that were never redacted or listed "
          "can't be detected.")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check")
    p.add_argument("resume")
    p.add_argument("form")
    p.add_argument("--work", default=WORK_DIR)
    p.set_defaults(fn=cmd_check)
    args = ap.parse_args()
    try:
        return args.fn(args)
    except Stop as e:
        print("STOP: %s" % e)
    except Exception as e:
        # A traceback or message could quote the document or the file's name.
        print("STOP: Something went wrong while reading the files (%s)."
              % type(e).__name__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
