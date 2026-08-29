"""
Aggregate-only diagnostics for tracking down credit-card sign-convention
and institution-identification issues -- never row-level source content,
only counts/sums/percentiles and redacted merchant names already surfaced
elsewhere in the summary output.
"""

import pandas as pd

from .parse import is_credit_card_refund

def diagnose_credit_card_sign_conventions(master: pd.DataFrame) -> dict:
    """Aggregate-only diagnostics (counts/sums/percentiles -- never row
    content) for tracking down why a credit card's positive-amount rows
    might not just be refunds/excluded transfers. Institution names and
    Source_File filenames are the only strings included, both already
    routine in the run log.

    For each credit-card institution:
      - per_source_file_raw_sign_stats: count/sum of positive vs negative
        Raw_Amount, split by source file. Reveals whether a sign issue is
        concentrated in specific files/eras rather than uniform across the
        institution (which "trust unconditionally" implicitly assumed).
      - kept_positive_amount_rows / matches_refund_keyword /
        unexplained_positive_*: of the rows actually kept (transfers already
        excluded), how many positive-Amount rows are refunds vs genuinely
        unexplained -- and the size distribution of the unexplained ones, to
        distinguish "large lump-sum payments slipping past the transfer
        keyword list" (a keyword-coverage gap) from "small purchase-sized
        amounts with the wrong sign" (an actual polarity bug).
    """
    result = {}
    cc = master[master['Account_Type'] == 'credit_card']
    for inst, grp in cc.groupby('Institution'):
        per_file = {}
        for src, fgrp in grp.groupby('Source_File'):
            pos = fgrp[fgrp['Raw_Amount'] > 0]
            neg = fgrp[fgrp['Raw_Amount'] < 0]
            per_file[src] = {
                "count": int(len(fgrp)),
                "positive_count": int(len(pos)),
                "negative_count": int(len(neg)),
                "positive_sum": round(float(pos['Raw_Amount'].sum()), 2),
                "negative_sum": round(float(neg['Raw_Amount'].sum()), 2),
            }

        kept = grp[~grp['Is_Transfer']]
        positive_kept = kept[kept['Amount'] > 0]
        is_refund = positive_kept['Raw_Desc'].apply(is_credit_card_refund)
        unexplained = positive_kept[~is_refund]

        percentiles = {}
        if len(unexplained):
            q = unexplained['Amount'].quantile([0.1, 0.25, 0.5, 0.75, 0.9])
            percentiles = {f"p{int(k * 100)}": round(float(v), 2) for k, v in q.items()}

        result[inst] = {
            "per_source_file_raw_sign_stats": per_file,
            "kept_positive_amount_rows": int(len(positive_kept)),
            "matches_refund_keyword": int(is_refund.sum()),
            "unexplained_positive_count": int(len(unexplained)),
            "unexplained_positive_sum": round(float(unexplained['Amount'].sum()), 2),
            "unexplained_positive_amount_percentiles": percentiles,
        }
    return result

def diagnose_institution_identity(master: pd.DataFrame, institution: str, top_n: int = 15) -> dict:
    """Aggregate-only (redacted merchant names + sums/counts, same fields
    already surfaced in financial_summary.json's top_spending_merchants) --
    per Source_File for one institution, the top merchants by both negative
    (charge-shaped) and positive (credit-shaped) amount. Used to check
    whether a source file's transaction *content* actually looks like the
    institution identify_account() assigned it to, since a broad substring
    match in identify_account can misclassify an entire file (e.g. a
    checking account that happens to mention "American Express" in one bill
    -pay line getting classified as an Amex Credit Card statement)."""
    result = {}
    grp = master[master['Institution'] == institution]
    for src, fgrp in grp.groupby('Source_File'):
        neg = fgrp[fgrp['Amount'] < 0]
        pos = fgrp[fgrp['Amount'] > 0]
        top_neg = neg.groupby('Clean_Merchant')['Amount'].sum().abs().sort_values(ascending=False).head(top_n)
        top_pos = pos.groupby('Clean_Merchant')['Amount'].sum().sort_values(ascending=False).head(top_n)
        result[src] = {
            "row_count": int(len(fgrp)),
            "top_negative_amount_merchants": {k: round(float(v), 2) for k, v in top_neg.items()},
            "top_positive_amount_merchants": {k: round(float(v), 2) for k, v in top_pos.items()},
        }
    return result
