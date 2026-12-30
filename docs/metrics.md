# Metric definitions

Every metric is computed from counts and sums at the grain a chart shows; a mean is never averaged over means.
Every dashboard metric is hidden when its base is under the reporting minimum (n = 30 for the demo study).
Only reportable responses count (quality flags listed in `quality.excluded_flags` are removed).

| Metric | Definition | Table | Caveats |
| --- | --- | --- | --- |
| Overall liking | Mean on the 9-point hedonic scale (1 dislike extremely, 9 like extremely), with n and standard deviation; top-2-box (8-9) as a secondary. | `mart_product_scores` | Ordinal scale treated as interval. |
| Purchase intent | Share answering 4 or 5 ("probably" or "definitely would buy"). | `mart_product_scores` | Stated intent overstates buying. No confidence interval is computed yet. |
| Attribute rating | Mean per attribute on its scale. | `mart_attribute_scores` | |
| JAR shares | Too little (1-2), just about right (3), too much (4-5). | `mart_jar_penalty` | |
| JAR penalty | Mean liking of the just-right group minus the group's mean liking; weighted = penalty x group share. Shown only when the group is at least 20% of answers and both groups reach n. | `mart_jar_penalty` | A difference between groups, not proof that changing the product would recover the points. |
| Screened, qualified, incidence | Screened = passed the age and consent gate and answered the smoker question; qualified = answer in `screener.qualifying_values`; incidence = qualified / screened. | `mart_field_disposition` | Responses deleted by the gate are counted per day and survey in their own rows, never inside incidence. There is no "over quota" count. |
| Complete | Finished, reportable, with an overall liking answer. | `mart_field_disposition`, `mart_quota_progress` | |
| Quota progress | Completes per quota cell against `study.quotas`; "last 24 h" is measured back from the study's latest submission. | `mart_quota_progress` | |
| Drop-off | Reached, answered and dropped-here per question and week; conditional questions excluded. A response "reached" a question when it finished or answered the previous one. | `mart_question_dropoff` | Based on answers, not on page views. |
| Response quality | Share reportable and share per flag. | `mart_response_quality_daily` | |

**Base sizes.** Under n = 30 nothing is shown. Above it, a difference of a few tenths of a point between two
products is often noise: compare with the standard deviation and n.

**Monadic comparisons.** Each respondent tests one product, so products are compared between different groups of
people. Check that sample source and quota cell mix are similar before reading a difference as a product effect.

**Non-response bias.** Panel respondents who complete a test differ from those who do not. Nothing here corrects
for it, and results are not weighted.

NPS, CSAT and CES are supported question types; the demo does not use them and no mart computes them.
