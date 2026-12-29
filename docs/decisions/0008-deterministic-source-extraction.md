# ADR 0008: Deterministic source extraction

- **Status:** Accepted
- **Date:** 2026-12-28

## Context

The same commit must give the same hashes and line numbers on Windows and Linux. The owner's
global Git configuration converts line endings, and it must not be changed.

A test on 2026-12-28 on the owner's machine compared one commit in two forms. With line-ending
conversion on, checked-out files had different hashes from the committed files. Files read
directly from Git objects in a bare clone had the same hashes as the commit.

Checking out an untrusted repository also has risks: filters can run, symbolic links can point
elsewhere, and some file names do not work on Windows.

## Decision

Fetch into a bare repository and read files directly from Git objects. Never check out a working
tree.

1. Resolve the requested branch or commit to a full SHA, and read everything from that commit.
2. Fetch only the needed commit without older history. A test with a public GitHub repository
   confirmed that a commit can be fetched by its SHA.
3. Isolate Git for each command: ignore system and global configuration, disable prompts and
   redirects, allow only HTTPS, and set a timeout.
4. Skip symbolic links, submodules, Git LFS pointer files and binary files, and record the reason.
5. Calculate file hashes with SHA-256 from the raw bytes. Never convert line endings.
6. Decode files as UTF-8. Skip files that are not valid UTF-8 and record the reason.
7. Count lines by the line feed character. Process files in sorted path order.

## Alternatives

- **Normal clone with line-ending conversion turned off:** fixes the global setting, but a
  repository's own `.gitattributes` file can still request conversion.
- **Convert everything to LF after checkout:** hides the difference, but the hashes no longer
  describe the committed content.
- **Download a ZIP archive from GitHub:** avoids Git, but adds archive extraction risks and gives
  no objects for comparing commits.

## Consequences

- Hooks, checkout filters, Windows path limits and names that differ only in letter case cannot
  affect ingestion.
- Files in other encodings are not indexed. M1 reports how many are skipped, so this rule can be
  reviewed.
- GitHub also serves a renamed repository under its old name, without a redirect. The same
  repository can therefore be stored under two names. (Corrected on 2026-12-29 after a test.)
- M8 compares the trees of two commits, which does not need the history between them.
- Repository size must be watched while fetching, because Git has no simple size limit.
