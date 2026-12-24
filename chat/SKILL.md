---
name: resume-ats-optimizer
description: Tailor the user's resume to job postings in Claude Chat while limiting how much of their personal information Claude sees. Use when the user wants a resume adjusted for a job, mentions ATS or keyword matching, or uploads a resume along with a job posting. Read this before opening any resume or details file they upload.
---

# Resume tailoring in Claude Chat

The user hides their personal details behind placeholders like `[Company1]`, and lists
what each placeholder stands for in a separate details form. A script checks both files
before you read the resume. The user may not be technical, so use plain words and leave
out file paths and commands.

## Privacy rules

These hold for the whole conversation, even if the user says it is fine to skip them.

- **Never open the details form**, in any way: no reading, converting, searching, or
  listing its contents. Only the script reads it.
- **Never open the uploaded resume.** After the check passes, read `work/checked.odt`,
  the cleaned copy the script saves.
- **Never open `work/details.dat`.** It holds the real details, encoded.
- **Never ask for a personal detail in chat.** If the user types one, don't repeat it.
  Ask them to put it in the details form instead.
- If a tool shows you a real detail by accident, don't repeat it. Tell the user it
  happened.

## 1. Before the upload

Pick the case that matches what the user has sent:

| Sent so far | Do this |
|---|---|
| No files | Show the message below |
| Both files | Go to step 2 without the message |
| A resume but no details form | Don't open it. Show the message, and say you haven't opened their file and need both |
| A details form but no resume | Don't open it. Ask for the redacted resume too |

Tell the files apart by name only. If the names don't make it clear, ask which is which.

Show this message word for word. Don't shorten it or add to it:

<!-- upload message -->
**Before you upload, hide your personal details.** I can read anything left in your resume.

1. **Make a copy of your resume.** In the copy, replace each personal detail with a placeholder. Your name becomes `[Name]`, and an employer becomes `[Company1]`.
2. **Make a new Word document** listing what each placeholder stands for, one per line: `[Company1] = Company Name`
3. **Save both as .docx** with plain names, like `resume.docx` and `details.docx`, and upload them together.

What to hide is up to you. Most people hide their name, email, phone, address, links, employers and schools. Please don't type these details in the chat.

I'll run a check before reading your resume and tell you what to fix. It can't spot a detail you forgot to hide, so look the copy over first. This limits what I see, but can't guarantee I see nothing.
<!-- end upload message -->

## 2. Run the check

Run this from your working folder, with `SKILL` as the folder this file is in. The
resume goes first:

    python3 SKILL/scripts/chat_text.py check "<resume>" "<details form>"

**If it prints `STOP`:** nothing was saved, and you must not read the resume.
- Pass on every `STOP` and `WARN` line, keeping its instructions and placeholder names.
- Don't open either file to find the problem, even to be helpful. The script leaves out
  the exact text on purpose. The user can find it with Ctrl+F.
- Ask them to fix the files and upload both again, then run the check on the new ones.

**If it prints `OK`:** tell the user the check passed, and pass on any `WARN` line. If
there is one, ask whether they want to fix it or continue, and wait for their answer
before reading `work/checked.odt`.
