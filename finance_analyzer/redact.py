"""
PII redaction (names, account/reference numbers) and the alias-map I/O that
keeps redacted aliases stable across runs.
"""

import json
import logging
import os
import re

from .config import (
    ALIAS_MAP_FILENAME,
    CODE_PREFIXES_FILENAME,
    KNOWN_NAMES_FILENAME,
    _BANKING_VOCAB,
    _NAME_TRIGGER_RE,
    _P2P_SIGNAL_RE,
    _PERSON_ALIAS_RE,
)

logger = logging.getLogger(__name__)

def load_alias_map(private_dir: str) -> dict:
    path = os.path.join(private_dir, ALIAS_MAP_FILENAME)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"Could not read existing alias map at {path} ({e}); starting a fresh one.")
    return {}

def reset_generic_account_aliases(alias_map: dict) -> int:
    """Strips any ACCOUNT::* entry whose cached alias VALUE is a bare
    account-type word (with an optional trailing disambiguating number) --
    "Checking 3", "Credit Card 2" -- rather than a real bank name. Matches
    on the value's shape only, never inspects institution/discriminator
    key content, so this stays blind the same way load_alias_map/
    save_alias_map already are: it removes entries without ever showing
    Claude what real institution or account they belonged to.

    Exists because get_account_alias's cache-hit path (`if key in
    alias_map: return alias_map[key]`) returns whatever was minted the
    FIRST time a given institution+discriminator combo was seen, even if
    later code changes would mint something better today (e.g. an older
    global type-counter fallback -- "Checking 1", "Checking 2", "Checking
    3" incrementing across ALL institutions of that account type -- versus
    today's get_account_alias, which numbers PER institution and would
    produce "Chase Checking 2" style names instead). Removing the stale
    entry here forces a fresh mint under current logic on the next run,
    without needing --clear-cache (this touches only the alias map, not
    the parsed-transaction cache) and without a human ever needing to open
    private/pii_alias_map.json themselves.

    Returns the number of entries removed."""
    generic_re = re.compile(r'^(Checking|Savings|Credit Card)( \d+)?$')
    stale_keys = [k for k, v in alias_map.items() if k.startswith("ACCOUNT::") and generic_re.match(v)]
    for k in stale_keys:
        del alias_map[k]
    return len(stale_keys)

def save_alias_map(private_dir: str, alias_map: dict) -> str:
    os.makedirs(private_dir, exist_ok=True)
    path = os.path.join(private_dir, ALIAS_MAP_FILENAME)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(alias_map, f, indent=2, sort_keys=True)
    return path

def _next_person_index(alias_map: dict) -> int:
    indices = [int(m.group(1)) for v in alias_map.values() if (m := _PERSON_ALIAS_RE.match(v))]
    return (max(indices) + 1) if indices else 1

def get_account_alias(institution: str, acct_type: str, alias_map: dict, discriminator: str | None = None) -> str:
    """Builds a stable, human-readable alias for one account. When a
    discriminator (the last 4 digits of the account number, see
    extract_account_discriminator in parse.py) is available, the alias is
    "{institution} ...{digits}" -- unique per real account without any
    cross-run bookkeeping, since the same real account always yields the
    same digits. A truncated fragment like this identifies no one and
    can't be used to access the account (the same "PAN truncation"
    principle a bank's own "card ending in 1234" already relies on), so
    it's fine for this to appear anywhere Account_Alias does -- see
    CLAUDE.md.

    Without a discriminator (statement didn't print one we could find),
    falls back to the old sequential-numbering scheme so a genuinely
    ambiguous account still gets a distinct label: the institution name
    alone for the first such account, then "{institution} 2", "{institution} 3", ...

    Inherent limitation of the no-discriminator fallback: this function is
    stateless per call (called once per transaction row/observation, many
    times for the same real account), so idempotency ("same account called
    again returns the same alias") and disambiguation ("a different
    account gets a different alias") both rely on the key. With no digits
    to key on, two DIFFERENT accounts of the same institution+type that
    BOTH lack an extractable discriminator will still collide into one
    alias -- there's nothing else stable across a real account's separate
    monthly statement files to distinguish them by (source_file changes
    every month even for the same account, so keying on it instead would
    trade this problem for a worse one: a new alias minted every month).
    This is the same limitation the pre-existing sequential numbering had
    for any two same-institution accounts, just narrower now -- an account
    whose statement DOES print a recognizable account number is fully
    disambiguated; only the "neither account's statement format is
    recognized" case still collides.
    """
    key = f"ACCOUNT::{institution}::{discriminator}" if discriminator else f"ACCOUNT::{institution}"
    if key in alias_map:
        return alias_map[key]
    if discriminator:
        alias = f"{institution} ...{discriminator}"
    else:
        existing = sum(1 for k in alias_map if k.startswith(f"ACCOUNT::{institution}"))
        alias = institution if existing == 0 else f"{institution} {existing + 1}"
    alias_map[key] = alias
    return alias

def get_person_alias(name_key: str, alias_map: dict) -> str:
    key = f"PERSON::{name_key.upper()}"
    if key in alias_map:
        return alias_map[key]
    alias = f"PERSON_{_next_person_index(alias_map)}"
    alias_map[key] = alias
    return alias

def load_known_names(private_dir: str) -> list:
    path = os.path.join(private_dir, KNOWN_NAMES_FILENAME)
    names = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if line:
                    names.append(line)
    return names

def load_code_prefixes(private_dir: str) -> tuple:
    path = os.path.join(private_dir, CODE_PREFIXES_FILENAME)
    prefixes = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].strip().upper()
                if line:
                    prefixes.append(line)
    return tuple(prefixes)

def _middle_component(word: str) -> str:
    # Matches the middle word in full ("Michael") OR reduced to just its
    # initial ("N" / "N.") -- statements render a middle name either way,
    # and the user shouldn't have to add a separate known_names.txt line
    # just to cover the initial form.
    return f"(?:{re.escape(word)}|{re.escape(word[0])}\\.?)"

def build_known_name_lookup(names: list, alias_map: dict) -> tuple:
    """Pre-registers one alias per (first, last) identity (reusing an
    existing alias if this identity was seen in a previous run) and
    compiles ONE combined regex per identity matching every way bank/ACH
    descriptors render it: forward order ("John Doe"), reversed with
    an optional comma ("Doe,John" -- NACHA/ACH descriptors commonly do
    LAST,FIRST), a middle name present in full or reduced to an initial
    ("John Michael Doe" / "John M Doe" / "John M. Doe"),
    first-initial-plus-last ("J Doe"), last-plus-initial, and (for
    names >=4 chars, to avoid colliding with unrelated short words) either
    name standing alone.

    All known_names.txt lines are grouped by (first, last) BEFORE building
    any pattern, and every variant they contribute (different/no middle
    name) is folded into that ONE group's pattern. This matters for two
    reasons:
      - Alias identity: "John Doe" and "John Michael Doe" (with/
        without a middle name) are the same person and must collapse onto
        one PERSON_N, while "Jane Doe" and "Amy Doe" (different
        first name, same shared surname) are correctly kept distinct.
      - Match correctness: if the two lines above were compiled as two
        SEPARATE regex entries instead of merged into one, each still
        carries its own solo-"John"/solo-"Doe" fallback (added so a
        bare surname mention still gets caught). Processed as separate
        entries, whichever one runs first can match "John" and "Doe"
        as two independent solo hits before the other entry's full 2-word
        pattern ever gets a chance at the clean, complete match -- which is
        exactly how "John Doe" was coming out as two different
        aliases stitched together (e.g. "Person_5_1 Person_1") instead of
        one. Merging first removes the competition: there is only one
        pattern for this person, and within it every full-name alternative
        is tried (longest-first) before the solo fallback ever gets a look.

    Returns (full_lookup, solo_lookup) -- two SEPARATE lists, meant to be
    applied in two full passes over the text (see redact_memo): every
    person's full-name pattern first, across everyone, THEN every person's
    solo first/last fallback, across everyone. This is the fix for a third
    case the same-person merge above doesn't cover: two DIFFERENT people
    sharing a surname ("Jane Doe", "Amy Doe"). If solo fallbacks
    ran interleaved with full patterns, Jane's own group processing
    before Amy's could have its solo-"Doe" fallback fire on "Amy
    Doe" before Amy's own full 2-word match ever got a chance,
    misattributing a shared surname to the wrong person's alias. Running
    every full pattern first closes that gap: by the time any solo
    fallback runs, every occurrence that had a full match available has
    already been consumed by it.
    """
    groups = {}
    order = []
    for name in names:
        words = re.findall(r"[A-Za-z']+", name)
        if not words:
            continue
        key = (words[0].upper(), words[-1].upper())
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(words)

    full_entries, solo_entries = [], []
    for key in order:
        variants = groups[key]
        first0, last0 = key
        alias = get_person_alias(f"{first0}::{last0}", alias_map)

        full = set()
        glued = set()
        max_words = 1
        for words in variants:
            first, last, middle = words[0], words[-1], words[1:-1]
            max_words = max(max_words, len(words))
            middle_parts = [_middle_component(w) for w in middle]
            full.add(r"\s*".join([re.escape(first)] + middle_parts + [re.escape(last)]))
            if len(words) > 1:
                full.add(re.escape(last) + r"\s*,?\s*" + r"\s*".join([re.escape(first)] + middle_parts))
                full.add(re.escape(first[0]) + r"\.?\s*" + re.escape(last))
                full.add(re.escape(last) + r"\s*,?\s*" + re.escape(first[0]) + r"\.?")
                # Unguarded: the exact word sequence glued with zero
                # separators at all, e.g. "zellejohndoeconf" -- PDF/
                # bank text routinely glues a sender's name directly onto
                # surrounding words with no space whatsoever. Only the
                # literal (non-initial) middle form is glued this way; a
                # glued middle-initial is too short to safely match mid-word.
                glued.add("".join(re.escape(w) for w in words))

        # Alternation tries alternatives left-to-right and stops at the
        # first match -- it does not prefer the longest one -- so sort
        # longest-first to make sure a full name always wins over a solo
        # fallback when both would match at the same position.
        full_sorted = sorted(full, key=len, reverse=True)
        parts = [r"(?<![A-Za-z])(?:" + "|".join(full_sorted) + r")(?![A-Za-z])"]
        parts.extend(sorted(glued, key=len, reverse=True))
        full_entries.append((max_words, re.compile("(?:" + "|".join(parts) + ")", re.IGNORECASE), alias))

        # Solo first/last fallback: added ONCE per (first,last) identity,
        # not once per known_names.txt line, and kept in a SEPARATE list
        # applied only after every person's full pattern has had a chance
        # (see docstring) so it can't out-compete a fuller match -- for
        # this same person OR a different one sharing the first/last word.
        solo = set()
        if len(first0) >= 4:
            solo.add(re.escape(first0))
        if len(last0) >= 4:
            solo.add(re.escape(last0))
        if solo:
            solo_pattern = re.compile(
                r"(?<![A-Za-z])(?:" + "|".join(sorted(solo, key=len, reverse=True)) + r")(?![A-Za-z])",
                re.IGNORECASE,
            )
            solo_entries.append((max_words, solo_pattern, alias))

    # Within each list, process whoever has the longer known variant first
    # -- mostly a tiebreaker now that same-person fragmentation is
    # eliminated by the grouping above, but still helps disambiguate a joint
    # ACH descriptor naming two people back to back.
    full_entries.sort(key=lambda e: e[0], reverse=True)
    solo_entries.sort(key=lambda e: e[0], reverse=True)
    return (
        [(pattern, alias) for _, pattern, alias in full_entries],
        [(pattern, alias) for _, pattern, alias in solo_entries],
    )

_VOWELS = frozenset("AEIOU")

def _looks_code_like(word: str, code_prefixes: tuple = ()) -> bool:
    """Heuristic for 'this is a confirmation/reference code, not a name
    component' -- used only to decide whether a word gets folded into an
    unknown sender's alias key. Real names in this dataset (Doe,
    Priya, Raman, Kumar, Rao...) never run more than 2-3
    consonants in a row and are rarely a single 10+ character token;
    machine-generated codes (CTIJZUDMZCKZ, BACCBCBE) routinely do both.

    Neither check catches a SHORT code (4-6 letters, e.g. "BACE") that
    happens to look just as name-shaped as a real short surname -- spelling
    alone genuinely can't tell those apart. `code_prefixes` (from
    private/known_code_prefixes.txt) closes that gap for codes that share a
    fixed prefix -- reliable once observed a few times, even though no
    single instance is individually distinguishable from a name.
    """
    upper = word.upper()
    if any(upper.startswith(p) for p in code_prefixes):
        return True
    if len(upper) >= 10:
        return True
    run = 0
    for ch in upper:
        if ch in _VOWELS:
            run = 0
        else:
            run += 1
            if run >= 4:
                return True
    return False

def _redact_name_spans(text: str, alias_map: dict, code_prefixes: tuple = ()) -> str:
    def repl(m):
        trigger, span = m.group(1), m.group(2)
        # If the known-names pass already replaced this span (it runs
        # first), leave it alone -- don't fold an existing PERSON_N token
        # into a brand new, differently-keyed alias.
        if "PERSON_" in span.upper():
            return m.group(0)

        # Walk the span word by word and stop consuming into the name as
        # soon as we hit a vocab word ("CO", "ID", "FOR", ...), a chunk
        # that mixes letters and digits (a confirmation code glued onto the
        # name), or a chunk that just looks like a code (see
        # _looks_code_like). Earlier versions accepted any pure-alpha,
        # non-vocab word regardless of shape, so a trailing code sitting
        # right after a real 2-word name ("SANJAY KUMAR CTIJZUDMZCKZ")
        # got folded in as if it were part of the name itself. Anything
        # from the stop point onward is kept as plain trailing text instead
        # of being discarded or merged into the key.
        chunks = re.split(r"[\s,]+", span)
        name_words = []
        stop_at = len(chunks)
        for i, c in enumerate(chunks):
            if (c and re.fullmatch(r"[A-Za-z'.-]+", c)
                    and c.upper() not in _BANKING_VOCAB
                    and not _looks_code_like(c, code_prefixes)):
                name_words.append(c.strip(".-'"))
            else:
                stop_at = i
                break
        if not name_words:
            return m.group(0)

        # Canonicalize by (first, last) only -- exactly like
        # known_names.txt entries -- so the same unknown sender collapses
        # onto one alias whether or not a middle name/initial happened to
        # be present in this particular transaction's ACH descriptor.
        # Without this, "Kumar Kumar Rao" and "Kumar Rao" (the
        # same person, middle name present vs. absent across two different
        # transactions) minted two separate PERSON_N aliases.
        #
        # Sorted, not positional: for a KNOWN name (known_names.txt) we're
        # TOLD which word is the first name and which is the last, so a
        # reversed rendering in the text ("Doe,John") still maps back
        # to the one registered identity. For an unknown sender caught only
        # by this heuristic there's no such registration -- we only see
        # whatever order the raw text happened to use. Some ACH descriptors
        # render it FIRST LAST, others LAST FIRST with no comma to signal
        # which, so "Dave Harin" and "Harin Dave" are indistinguishable
        # from a positional read and would otherwise mint two aliases for
        # one real person. Sorting the two words alphabetically before
        # building the key makes the canon order-independent, so both
        # renderings land on the same alias. The (small, accepted) tradeoff
        # is that two genuinely different people whose names are an exact
        # first/last swap of each other ("John Smith" and "Smith John")
        # would incorrectly merge -- far rarer in practice than the same
        # person being rendered both ways across different transactions.
        canon = name_words[0].upper() if len(name_words) == 1 else "::".join(sorted([name_words[0].upper(), name_words[-1].upper()]))
        alias = get_person_alias(canon, alias_map)
        trailing = " ".join(chunks[stop_at:])
        return f"{trigger} {alias} {trailing}".rstrip() if trailing else f"{trigger} {alias}"
    return _NAME_TRIGGER_RE.sub(repl, text)

# Zelle/ACH confirmation codes (e.g. "BACCBCBE", "CTIJZUDMZCKZ", "0Jk66Jkjx")
# routinely sit right next to a name, glued with no separator or as their
# own space-delimited token. The digit-run strip only catches the ones that
# happen to contain 4+ consecutive digits; plenty are pure letters or a
# short digit/letter mix and would otherwise survive as noise stuck to the
# alias. There's no reliable way to tell a code from a genuine short word by
# spelling alone, so this targets it by POSITION instead: a token glued
# directly onto a PERSON_N alias, or a lone non-vocab token immediately
# following one, is almost always a code in this domain -- real memo
# content essentially never continues right after a redacted P2P name.
_GLUED_CODE_RE = re.compile(r"(PERSON_\d+)([A-Za-z0-9]{3,20})")
_TRAILING_CODE_RE = re.compile(r"(PERSON_\d+)([\s,]+)([A-Za-z0-9]{3,20})\b")

def _strip_trailing_codes(text: str) -> str:
    text = _GLUED_CODE_RE.sub(lambda m: m.group(1) if m.group(2).upper() not in _BANKING_VOCAB else m.group(0), text)
    text = _TRAILING_CODE_RE.sub(
        lambda m: m.group(1) if m.group(3).upper() not in _BANKING_VOCAB else m.group(0), text
    )
    return text

def redact_memo(text: str, alias_map: dict, known_name_lookup=((), ()), code_prefixes: tuple = ()) -> str:
    """Strip account/check/reference numbers and known/likely personal names
    from a raw statement memo while keeping the transactional gist (ZELLE
    PAYMENT, CHECK, merchant name, etc).

    `known_name_lookup` is (full_lookup, solo_lookup) from
    build_known_name_lookup. Three redaction layers, run in this order on
    purpose:

      1. full_lookup: every known person's full-name pattern (forward,
         reversed, initial forms, glued), across ALL known people. Must run
         before anything else so a complete match always wins.
      2. solo_lookup: every known person's standalone first/last-name
         fallback, across all known people, run only AFTER every full
         pattern has had its turn. Splitting this into its own later pass
         (rather than interleaving per-person like an earlier version did)
         is what stops two different people who share a surname from
         cross-contaminating each other's alias -- without it, whichever
         person's group happened to run first could have its lone-surname
         fallback consume the OTHER person's occurrence before that
         person's own full match ever got a chance.
      3. _P2P_SIGNAL_RE + _redact_name_spans: a heuristic fallback for
         senders NOT in the denylist at all, firing only on transactions
         that already look like a person-to-person transfer, redacting
         whatever immediately follows a from/to/indn-style trigger. It
         explicitly skips over spans steps 1-2 already replaced (the
         "PERSON_" guard) so it can never re-enter and mangle an existing
         alias into garbage.

    All three replace the name with a stable PERSON_N alias so recurring
    transfers to the same person still show up as a pattern.
    """
    if not isinstance(text, str) or not text.strip():
        return "Unknown"

    text = re.sub(r"[#*]\S+", "", text)
    # A bare "CONF#"/"CONFIRMATION #" marker plus the code after it is
    # never useful gist regardless of what's next to it, so this runs
    # unconditionally rather than depending on the PERSON_N-adjacency
    # cleanup below to catch it.
    text = re.sub(r"\bconf(?:irmation)?\s*#?\s*[A-Za-z0-9]{2,20}\b", "", text, flags=re.IGNORECASE)
    # No \b boundaries: PDF extraction routinely glues a long digit run
    # directly onto the following word with no space ("...459551New York"),
    # and \b\d{4,}\b would never match there since both sides are \w chars.
    text = re.sub(r"\d{4,}", "", text)

    full_lookup, solo_lookup = known_name_lookup
    for pattern, alias in full_lookup:
        text = pattern.sub(alias, text)
    for pattern, alias in solo_lookup:
        text = pattern.sub(alias, text)

    if _P2P_SIGNAL_RE.search(text):
        text = _redact_name_spans(text, alias_map, code_prefixes)

    text = _strip_trailing_codes(text)

    result = re.sub(r"\s+", " ", text).strip()
    return result.title() if result else "Unknown"

def shorten_merchant(redacted_text: str, max_len: int = 30) -> str:
    if not redacted_text:
        return "Unknown"
    return redacted_text[:max_len].rstrip()
