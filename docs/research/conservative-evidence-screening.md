# Conservative claim-evidence screening

## Purpose

The claim critic is a deterministic metadata and reported-relation screen. It is not a systematic review, risk-of-bias assessment, GRADE assessment, meta-analysis, or independent verification of source contents.

## Status vocabulary

- \`unsupported\`: no evidence records are linked to the claim.
- \`conflicting\`: at least one linked record is marked as contradicting the claim. This flags a conflict; it does not determine which side is correct.
- \`uncertain\`: evidence records exist, but none is marked as supporting. Uncertain records are not counted as support or refutation.
- \`abstract_only\`: at least one record is marked supporting, and all linked evidence records are abstracts.
- \`supporting_evidence_present\`: at least one record is marked supporting and at least one record is classified as full text. This reports the recorded relation and evidence type only; it does **not** mean the claim is established or scientifically supported.

## Confidence values

Recorded confidence values are descriptive metadata only. The application does not establish that these scores are calibrated, independently assigned, or comparable across studies. They must not promote a claim to a supported status and are not a substitute for appraisal of study quality.

## What is not yet assessed

The current screen does not assess:
- study design, internal validity, or risk of bias;
- sample size, statistical power, effect size, or precision;
- directness and applicability to the claim;
- independence or overlap among studies;
- consistency, heterogeneity, publication bias, or selective reporting;
- whether an excerpt accurately represents the cited source;
- whether a source identifier, DOI, URL, page, or quotation has been independently verified.

A future evidence appraisal workflow must capture these dimensions explicitly and preserve the source locator and excerpt used for each judgment. Do not convert this screen into a scientific conclusion without that additional review.
