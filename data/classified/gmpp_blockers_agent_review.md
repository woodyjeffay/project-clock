# GMPP blocker proposals: agent second opinion

This is a second opinion only. The `decision` and `reviewer_note` columns are still empty for a human to fill in. My recommendations are in the `agent_recommendation`, `agent_quote` and `agent_note` columns of `gmpp_blockers_review.csv`.

## Counts (38 rows)

| Outcome | Rows |
|---|---|
| Agree (accept) | 30 (22 of the proposed `unknown`s, plus 8 tagged blockers) |
| Change to a different blocker | 7 (all to `unknown`) |
| Reject (not a delay) | 1 |

No row needed a new quote: every change is to `unknown` or `reject`. A Python check (whitespace-normalised substring of the named field) confirms all 16 proposed quotes on the rows I accept.

## Disagreements

| Project | Proposed | Recommendation | Reason |
|---|---|---|---|
| East West Rail Connection Stage 2 and 3 | planning_consent | unknown | The quote describes a future DCO dependency, not a reason the date moved. |
| Accelerated Houseblocks | delivery_contractor | unknown | The stated cause is a scope increase. The text names no contractor, technical or ministerial cause. |
| Small Secure Houseblocks | delivery_contractor | unknown | The stated cause is a scope change. Same reasoning as Accelerated Houseblocks. |
| Youth Investment Fund | delivery_contractor | unknown | An added MMC workstream slipped, and the text gives no reason for the slip. |
| Affordable Homes Programme | delivery_contractor | unknown | The schedule is unchanged. "GLA missed target" is an outcome, not a cause. |
| Shared Rural Network | policy_political | unknown | The quote explains a delayed start. The link to the end date is inferred. |
| HS2 Phase 1 | delivery_contractor | unknown | "Unachievable" is stated without a cause. |
| Boiler Upgrade Scheme | funding_spending_review | reject | This is a funded four-year extension, not a delay. |

## Where a human should look hardest

1. **Scope-change rows (Accelerated Houseblocks, Small Secure Houseblocks, Youth Investment Fund).** The text does give a reason (more or changed scope), but no category in the fixed set fits it without inference. `delivery_contractor` implies a supplier fault, and `policy_political` needs scope set by ministers, which the text does not say. I chose `unknown`, but its definition says "no reason given", which is not quite true here. A human should decide whether to keep `unknown` or add a scope-change category.
2. **Boiler Upgrade Scheme.** Rejecting it here only stops a blocker being shown. The project probably should not be counted as late at all, which is a decision upstream of this file.
3. **Shared Rural Network.** If the original baseline end date was 20 years from an earlier planned start, then `policy_political` (Brexit negotiations delayed the start) could be justified. Check the baseline first.
4. **Weak accepts.**
   - Submarine Waterfront Infrastructure: the reason, "challenges in the delivery environment", is vague.
   - Geological Disposal Facility: the quote comes from the DCA rationale, not the end-date narrative.
   - Brownfield, Infrastructure & Land: an approved reprofile of spend, not a funding shortfall.
   - East Coast Digital: a key milestone slipped, but the baseline end date has not moved yet.
