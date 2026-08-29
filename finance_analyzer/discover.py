"""
Deterministic bootstrap helpers for the private/ config files
(known_names.txt, known_code_prefixes.txt, account_filename_overrides.txt,
known_transfer_keywords.txt).

Each discover_* function here reads raw_csvs/pdf_statements/private the
same way process_finances.py already does (regex/pandas/pdfplumber, no AI
in the loop) and returns candidate lines for ONE private config file.
run_discovery() writes those candidates to a sibling "*.suggested.txt"
file next to the real one -- it NEVER writes to the live config file
itself, so nothing here changes pipeline behavior until a human opens the
suggestion file, reviews it, and merges what they want into the real one.

This module (like process_finances.py itself) is exactly the kind of code
CLAUDE.md means when it says raw statement access must go through
deterministic code, never through an AI reading the file directly: an AI
assistant runs this module, but never opens raw_csvs/, pdf_statements/,
private/, or the *.suggested.txt files it produces.
"""
import glob
import logging
import os
import re

import pandas as pd

from .config import _NAME_TRIGGER_RE, load_extra_transfer_patterns
from .identify import ACCOUNT_OVERRIDES_FILENAME, load_account_overrides
from .metrics import resolve_cross_file_duplicate_accounts
from .parse import is_income, is_internal_transfer, parse_csv_file, parse_pdf_file
from .redact import CODE_PREFIXES_FILENAME, KNOWN_NAMES_FILENAME, _looks_code_like, load_alias_map, load_code_prefixes, load_known_names

logger = logging.getLogger(__name__)

TRANSFER_KEYWORDS_SUGGESTED_FILENAME = "known_transfer_keywords.suggested.txt"


def _parse_master(raw_csv_dir: str, pdf_dir: str, private_dir: str = None) -> pd.DataFrame | None:
    """Shared by every discover_* below that needs transaction-level data.
    Deliberately simpler than cli._parse_all_sources -- no Mongo cache, no
    future-date filtering -- because discovery only ever reads the result,
    it never feeds it into the real pipeline.

    Applies whatever account_filename_overrides.txt ALREADY has (when
    private_dir is given) before parsing, same as the real pipeline does --
    otherwise every discover_* function would re-flag a file the user
    already resolved via a confirmed override as still "unidentified",
    forever, since identify_account with zero overrides can never see that
    override exists.
    """
    account_overrides, discriminator_overrides = load_account_overrides(private_dir) if private_dir else ({}, {})
    frames = []
    for f in glob.glob(os.path.join(raw_csv_dir, "*.csv")):
        df = parse_csv_file(f, account_overrides=account_overrides, discriminator_overrides=discriminator_overrides)
        if not df.empty:
            frames.append(df)
    for f in glob.glob(os.path.join(pdf_dir, "*.pdf")):
        df = parse_pdf_file(f, account_overrides=account_overrides)
        if not df.empty:
            frames.append(df)
    if not frames:
        return None
    return pd.concat(frames, ignore_index=True)


def _account_override_lines_from_master(master: pd.DataFrame) -> list[str]:
    lines = []
    fallback_mask = (master['Institution'] == "Secondary Checking") | master['Institution'].str.startswith("Unidentified")
    for source_file in sorted(master.loc[fallback_mask, 'Source_File'].unique()):
        stem = os.path.splitext(source_file)[0]
        lines.append(f"# {source_file}: no bank fingerprint matched -- open this file yourself to find the")
        lines.append(f"# real institution, then fill it in below (delete this pair of lines if you'd")
        lines.append(f"# rather leave it as a generic fallback account).")
        lines.append(f"{stem} | <FILL IN INSTITUTION, e.g. \"Chase Checking\"> | |")

    _, merge_log = resolve_cross_file_duplicate_accounts(master)
    for entry in merge_log:
        disc = entry.get("merged_into_discriminator")
        if not disc:
            continue
        stem = os.path.splitext(entry["source_file"])[0]
        lines.append(f"# {entry['source_file']}: cross-file (Date, Amount) overlap analysis found this is")
        lines.append(f"# the same real account as the one ending in {disc} -- confirm before adding.")
        lines.append(f"{stem} | {entry['institution']} | {entry['account_type']} | {disc}")

    return lines


def discover_account_overrides(raw_csv_dir: str, pdf_dir: str, private_dir: str = None) -> list[str]:
    """Two sources of candidates, both already computed by existing,
    reviewed pipeline logic -- this just surfaces them in
    account_filename_overrides.txt's own format instead of only a log
    line:
      1. Every Source_File identify_account() -- with whatever overrides
         private_dir already has confirmed, so an already-resolved file
         never gets re-flagged forever -- could STILL only classify via
         its generic fallback ("Secondary Checking" / "Unidentified
         Credit Card"). These need a human to actually open the file and
         say what it really is; code can't guess an institution name for
         content it was never allowed to read.
      2. Every Source_File resolve_cross_file_duplicate_accounts (metrics.py)
         confidently merged into an existing account's discriminator --
         these are pre-computed answers, just needing a human's
         confirmation before being made permanent.
    """
    master = _parse_master(raw_csv_dir, pdf_dir, private_dir)
    if master is None:
        return []
    return _account_override_lines_from_master(master)


def discover_known_names(private_dir: str) -> list[str]:
    """Compares private/pii_alias_map.json (every PERSON alias minted so
    far, from a prior pipeline run) against private/known_names.txt (the
    stable registry). A PERSON alias not backed by a known_names.txt entry
    was minted by the unknown-sender heuristic (_redact_name_spans in
    redact.py) instead -- it still gets redacted correctly today, but its
    alias isn't guaranteed stable (see build_known_name_lookup's
    docstring: a same-surname collision, or a middle-name variant showing
    up later, can fragment it into two different PERSON_N's across runs).
    Registering it here is what makes it stable.

    Requires the pipeline to have been run at least once already (nothing
    to compare against on a brand-new private/ directory).
    """
    alias_map = load_alias_map(private_dir)
    known_names = load_known_names(private_dir)

    # known_names.txt grouping key mirrors build_known_name_lookup exactly
    # (group by first/last word, case-insensitive) -- but that function
    # keys the alias on the UNSORTED (first, last) pair while the
    # unknown-sender path (redact.py's _redact_name_spans) keys on the
    # SORTED pair, so a name registered here can appear under either
    # ordering in the alias map depending on which path minted it first.
    # Checking both orderings means we only ever flag a genuinely
    # unregistered person, never a false positive on an already-known one.
    covered = set()
    for name in known_names:
        words = re.findall(r"[A-Za-z']+", name)
        if len(words) >= 2:
            first, last = words[0].upper(), words[-1].upper()
            covered.add(f"{first}::{last}")
            covered.add("::".join(sorted([first, last])))

    lines = []
    for key, alias in sorted(alias_map.items()):
        if not key.startswith("PERSON::"):
            continue
        canon = key[len("PERSON::"):]
        if canon in covered:
            continue
        if "::" not in canon:
            # A solo first-or-last-only alias -- there's no second word to
            # reconstruct a full name from, so there's nothing useful to
            # suggest adding; known_names.txt needs at least two words.
            continue
        first, second = canon.split("::", 1)
        lines.append(f"# alias {alias}: not registered in known_names.txt -- order below is a guess")
        lines.append(f"# (delete/reorder as needed; this is exactly the name text found in a statement).")
        lines.append(f"{first.title()} {second.title()}")

    return lines


def discover_code_prefixes(raw_csv_dir: str, pdf_dir: str, private_dir: str, min_occurrences: int = 5) -> list[str]:
    """Heuristic only, unlike the other three discover_* functions -- there
    is no deterministic way to tell "a short, recurring bank confirmation
    code" apart from "a short, recurring real surname" by spelling alone
    (see _looks_code_like's own docstring). This surfaces short
    (3-8 letter) tokens sitting right after a name-trigger phrase
    ("from ", "indn:", ...) that _looks_code_like's existing checks did
    NOT already catch, clustered by their first 3 letters, and reports a
    prefix only if it recurred at least `min_occurrences` times across
    different transactions -- a real shared code prefix from one bank
    should recur far more often than a coincidental run of short surnames
    starting the same way. Needs a human to actually confirm each one
    before adding it to known_code_prefixes.txt.
    """
    master = _parse_master(raw_csv_dir, pdf_dir, private_dir)
    if master is None:
        return []
    return _code_prefix_lines_from_master(master, private_dir, min_occurrences)


def _code_prefix_lines_from_master(master: pd.DataFrame, private_dir: str, min_occurrences: int) -> list[str]:
    existing_prefixes = load_code_prefixes(private_dir)

    counts = {}
    for desc in master['Raw_Desc'].dropna().astype(str):
        for m in _NAME_TRIGGER_RE.finditer(desc):
            span = m.group(2) or ""
            for chunk in re.split(r"[\s,]+", span.strip())[:3]:
                if not re.fullmatch(r"[A-Za-z]{3,8}", chunk):
                    continue
                if _looks_code_like(chunk, existing_prefixes):
                    continue
                prefix = chunk[:3].upper()
                counts[prefix] = counts.get(prefix, 0) + 1

    lines = []
    for prefix, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        if n < min_occurrences:
            continue
        lines.append(f"# seen as the first 3 letters of {n} different short, name-shaped tokens")
        lines.append(f"# sitting right after a name trigger (\"from\", \"indn:\", ...) -- confirm this is")
        lines.append(f"# actually a confirmation-code prefix (not a common surname start) before adding.")
        lines.append(prefix)

    return lines


def discover_transfer_keywords(raw_csv_dir: str, pdf_dir: str, private_dir: str, min_occurrences: int = 2) -> list[str]:
    """Looks for a registered known_names.txt name showing up (glued or
    spaced) inside a transaction description that ISN'T already classified
    as a transfer or as income -- exactly the shape of the original
    "johndoebofa" / "transfer.*doe" cases this whole mechanism replaced:
    a self-transfer memo that only reads as one because it embeds this
    specific person's own name. Needs known_names.txt populated first
    (nothing to check against otherwise).
    """
    master = _parse_master(raw_csv_dir, pdf_dir, private_dir)
    if master is None:
        return []
    return _transfer_keyword_lines_from_master(master, private_dir, min_occurrences)


def _transfer_keyword_lines_from_master(master: pd.DataFrame, private_dir: str, min_occurrences: int) -> list[str]:
    names = load_known_names(private_dir)
    if not names:
        return []
    extra_patterns = load_extra_transfer_patterns(private_dir)

    name_tokens = set()
    for name in names:
        for word in re.findall(r"[A-Za-z']+", name):
            if len(word) >= 3:
                name_tokens.add(word.lower())

    counts = {}
    for desc in master['Raw_Desc'].dropna().astype(str):
        if is_internal_transfer(desc, extra_patterns) or is_income(desc):
            continue
        low_glued = re.sub(r"[^a-z]", "", desc.lower())
        for token in name_tokens:
            if token in low_glued:
                counts[token] = counts.get(token, 0) + 1

    lines = []
    for token, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        if n < min_occurrences:
            continue
        lines.append(f"# '{token}' (from known_names.txt) appears in {n} description(s) not currently")
        lines.append(f"# classified as a transfer or income -- open redacted_ledger.csv yourself to")
        lines.append(f"# check the actual phrasing before turning this into a real pattern.")
        lines.append(f"transfer.*{token}")

    return lines


def run_discovery(raw_csv_dir: str, pdf_dir: str, private_dir: str) -> dict:
    """Runs all four discover_* functions and writes each one's candidates
    to private/<name>.suggested.txt (never to the live file). Returns
    {filename: candidate_count} so a caller can print a summary without
    this module -- or anything calling it -- ever reading the content
    back.

    Parses raw_csv_dir/pdf_dir exactly ONCE and reuses that `master` frame
    for account-override, code-prefix, and transfer-keyword discovery
    (via the `_*_from_master` helpers each discover_* wraps) -- calling
    the three public discover_* functions here instead would each
    independently re-parse every PDF from scratch, tripling an already
    expensive (multi-minute, for a few hundred PDFs) full parse for no
    benefit.
    """
    os.makedirs(private_dir, exist_ok=True)
    master = _parse_master(raw_csv_dir, pdf_dir, private_dir)

    jobs = [
        (ACCOUNT_OVERRIDES_FILENAME, _account_override_lines_from_master(master) if master is not None else []),
        (KNOWN_NAMES_FILENAME, discover_known_names(private_dir)),
        (CODE_PREFIXES_FILENAME, _code_prefix_lines_from_master(master, private_dir, min_occurrences=5) if master is not None else []),
        (TRANSFER_KEYWORDS_SUGGESTED_FILENAME.replace(".suggested", ""), _transfer_keyword_lines_from_master(master, private_dir, min_occurrences=2) if master is not None else []),
    ]
    counts = {}
    for base_filename, lines in jobs:
        suggested_name = base_filename.replace(".txt", ".suggested.txt")
        out_path = os.path.join(private_dir, suggested_name)
        entry_count = sum(1 for l in lines if l and not l.startswith("#"))
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(f"# Generated by `python process_finances.py --discover`.\n")
            f.write(f"# {entry_count} candidate line(s) below -- REVIEW EACH ONE, then copy what you\n")
            f.write(f"# want (fixing any placeholder/guessed values) into {base_filename}.\n")
            f.write(f"# This file itself is never read by the pipeline.\n\n")
            f.write("\n".join(lines))
            f.write("\n")
        counts[suggested_name] = entry_count
        logger.info(f"[DISCOVERY] {suggested_name}: {entry_count} candidate(s) -- review before merging into {base_filename}.")
    return counts
