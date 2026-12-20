# Concept

## What it is

One local system for building a case from records, in court or in research. It takes in the records a person has (PDFs, scans, Word files, email, text messages, and notes) and keeps every fact with the words and the place it comes from. Before the person sends anything, it checks the draft against that record. Its output is a receipt: what a document rests on, what was checked, and what was not.

## The problem

People who build a case from records run into the same failures:

- **Facts drift from their sources.** A date or a figure is repeated from memory, a summary, or an earlier draft, and nobody checks it again.
- **Quotes get paraphrased** into words the source never said.
- **AI drafting tools can invent citations and misquote sources**, and the person who signs the document answers for it.
- **The records are private** (children, health, and money), so sending them to a cloud service is a risk in itself.
- **A search that finds nothing is read as proof that nothing exists**, when the file was never read or its scan never OCRed.

## Where it comes from

Two systems already in daily use reached the same rules separately, for unrelated work: one for research, one for a large set of legal records (the rules are listed in `AGENTS.md`). A third design, release receipts for recorded music, adds the receipt. Collator is what the three share.

## What it does

- **Intake.** Files are copied in unchanged, fingerprinted, and given a plain-text twin with page and line markers. Scans are OCRed on the computer.
- **Find.** One search across everything, giving the file, page, and line of every hit, and a report of what could not be read.
- **Records.** Facts and events, each with its source, its place, the exact words, and a reason for every change. A quote is checked word for word when it is written.
- **Timeline.** A chronology built from the records, with every line's proof beside it.
- **Check before it leaves.** A draft's quotes, citations, dates, and figures are checked against the record. A citation to something that is not in the record is flagged as unread. Private details are found before export: account numbers, and names the person has listed as private.
- **Receipts.** A sealed list of the files a document or a release rests on, with their fingerprints and the checks that ran, and a command that verifies it later.
- **Rules for any AI assistant.** Each workspace carries rule files, so an assistant (Claude Code, Codex, or a local model) verifies before it asserts and never sends anything.

## Who it serves

- **People representing themselves in court:** a timeline with proof, and a filing checked before it is filed, all on their own computer.
- **Researchers with private archives:** a manuscript checked against its data and its sources; records sealed before verification; and, later, archive coding tied to checked quotes, on their own machines.
- **Others with the same problem:** lawyers in small practices, journalists, people with insurance or benefits claims, and caregivers keeping medical records.

## What exists (searched before version 1)

- Commercial chronology tools for lawyers, in the cloud: [CaseMap+ AI](https://lexisnexis.com/en-us/products/casemap.page), [CaseFleet](https://casefleet.com/comparisons/casemap-alternative), MasterFile, Everlaw, and Mary Technology.
- Commercial tools for people representing themselves: [EvenSteven](https://www.pr.com/press-release/961284) and [CourtReady](https://peerpush.net/p/courtready).
- Open source, in pieces: [Exhibiter](https://pypi.org/project/exhibiter/0.10.2/) organizes litigation evidence, and the Free Law Project's [Litigant Portal](https://wiki.free.law/c/litigant-portal) is a navigator that courts host.
- Quote and citation checks for manuscripts: [citations](https://pypi.org/project/citations/), [citefact](https://pypi.org/project/citefact/), and [CiteVahti](https://pypi.org/project/citevahti/0.26.0/). AI-assisted coding for research: [quallmer](https://cran.r-project.org/web/packages/quallmer/index.html), in R.
- Provenance: [C2PA Content Credentials](https://c2pa.org/specifications/specifications/2.0/specs/C2PA_Specification.html), an open standard for media that records origin and does not verify accuracy, and [Writermark](https://www.writermark.org/), which records writing sessions.

**What looks open** (a reading of these searches, not a full survey): one local, open tool that does all of it for one person. It would take in mixed records, keep facts with checked quotes, check drafts before they leave, and issue receipts, with nothing sent anywhere.

## What it does not show

- A fingerprint proves that a file has not changed since it was sealed. Proving when it existed needs an outside timestamp.
- A check shows that a draft matches the record, not that the record is true.
- It cannot show what happened off the record.
- It is not legal advice, and it does not replace a lawyer.
