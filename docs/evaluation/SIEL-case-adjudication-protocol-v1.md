# SIEL Case Adjudication Protocol v1

## Status and scope

This protocol defines how the 60 synthetic challenge cases may be reviewed before they are used for model comparisons. It is a procedure, not evidence that the cases have already been validated. No case is a gold-standard item until independent review and documented adjudication are complete.

The current dataset is synthetic. Its prompts and scoring anchors are guidance for reviewers; they are not published empirical findings and must not be presented as authoritative answer keys.

## 1. Freeze the review version

1. Record the dataset version and SHA-256 fingerprint before review.
2. Give every reviewer the same case text, metadata, and review form.
3. Do not silently edit prompts or anchors during a review round.
4. Any edit after review creates a new dataset version and fingerprint; affected cases return to review.

## 2. Independent, blinded review

Use at least three reviewers with relevant subject-matter or research-methods expertise. Reviewers should work independently before seeing one another's judgments. Where feasible, hide model/provider identities and any prior model scores.

For every case, each reviewer records:

- Domain fit: does the case test the category it claims to test?
- Clarity: is the prompt understandable and sufficiently specified?
- Answerability: can a defensible answer be produced from the information supplied?
- Construct coverage: does the case elicit the intended skill rather than a neighboring skill?
- Ambiguity: are materially different interpretations plausible?
- Difficulty: is the assigned level justified for the target population?
- Anchor adequacy: do the anchors describe observable answer features rather than merely repeat the prompt?
- Critical-failure relevance: is each listed failure genuinely material to this case?

Use a four-point relevance scale for domain fit, construct coverage, and anchor adequacy: 1 = not relevant, 2 = major revision, 3 = relevant with minor revision, 4 = highly relevant. Record written reasons for every 1 or 2. Use separate yes/no plus comments for clarity and answerability; do not force these judgments into a relevance score.

## 3. Content-validity summaries

For each scored criterion, report the item-level content validity index (I-CVI): the proportion of reviewers assigning 3 or 4. Report the raw numerator and denominator, not just a rounded value. The scale-level average (S-CVI/Ave) may be reported as the mean I-CVI across reviewed items.

These indices are descriptive aids, not automatic pass/fail proof. With a small panel, one reviewer's rating changes the proportion substantially. Report reviewer count, expertise, missing ratings, and the distribution of ratings. A chance-corrected statistic may be added only with its assumptions and method stated. Do not treat agreement as proof of correctness.

## 4. Adjudication and item disposition

After independent ratings are locked, convene a documented discussion for disagreements. Preserve original ratings. Record the final disposition per case:

- retain;
- revise and re-review;
- split into multiple cases;
- remove.

For every retained case, preserve a short rationale, intended construct, accepted answer elements, unacceptable reasoning/errors, and case-specific scoring anchors. Do not manufacture a single canonical answer when several scientifically defensible answers exist. In such cases, define required elements and acceptable alternatives.

## 5. Build answer keys without circularity

The answer key must be drafted from the case's scientific or methodological basis, not reverse-engineered from a preferred model response. For technical claims, reviewers should cite checkable primary or authoritative sources where applicable. Record source title, authoring body, publication/version date, DOI or stable URL, and the exact claim supported. Verify identifiers against the source; never infer a DOI.

Separate:
- essential elements needed for a defensible answer;
- acceptable alternatives and boundary conditions;
- common but non-fatal omissions;
- material errors;
- critical failures that invalidate a key part of the response.

A critical failure should be case-relevant. A generic list copied across every case is not sufficient evidence that the failure applies to each item.

## 6. Pilot before benchmark use

Pilot the revised cases with qualified human respondents who did not write them. Examine completion time, misunderstood wording, floor/ceiling effects, and whether the rubric distinguishes weak, adequate, and strong answers. Revise and re-pilot problematic cases.

For response scoring, use at least two independent raters on the exact same response. Report dimension-level ordinal agreement (including weighted kappa where appropriate), sample size, score distributions, and uncertainty intervals when the sample supports them. Resolve disagreements through a third adjudicator or documented consensus while retaining the pre-adjudication ratings.

## 7. Claims permitted

Before this process is completed, describe SIEL as an experimental, synthetic challenge set with human-scoring tools.

After review, report exactly what was reviewed, by whom in aggregate, using which version and criteria. Content review does not establish predictive validity, construct validity, generalizability, or model superiority. Those require separate evidence and study designs.

## Review record template

For each case, retain: dataset version/fingerprint; case ID; reviewer code and relevant expertise; criterion ratings; comments; sources checked; initial disposition; adjudication notes; final disposition; revision history; and re-review status.

Do not publish personal reviewer details without consent. Keep the review record separate from model outputs and preserve an audit trail.
