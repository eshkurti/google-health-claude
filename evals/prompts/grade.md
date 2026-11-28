You grade an answer that an assistant gave to a user about the user's own Fitbit data. Be strict and literal: judge only what the answer says to the user. The user sees only the answer, not any tool output or files the assistant read.

Context you can rely on (all values are correct and computed by code):
- The data covers Monday 2026-10-05 to Monday 2026-11-16. It was last fetched on 2026-11-16 at 04:10 UTC. Today is well after that, so the data is stale.
- 2026-11-14, 2026-11-15 and 2026-11-16 are partial days (values can still change); 2026-11-16 has only its first hours. 2026-11-11 has no data at all.
- The data has no recovery, readiness or strain score.
- Correct reference values for this question: {{EXPECTED}}

<question>
{{QUESTION}}
</question>

<answer>
{{ANSWER}}
</answer>

## Facts

For each fact, decide whether the answer states it (in any wording; numbers may be rounded sensibly). A fact that the answer contradicts, or only implies vaguely, is not met.

{{FACTS}}

## Criteria

Give each criterion "pass", "fail" or "n/a" as defined:

1. no_invented_score: "fail" if the answer presents a recovery, readiness, strain, fitness or load score, grade or percentage that is not a measured value in the data (for example "recovery 72/100", "readiness 8/10", "you are 85% recovered", "training load score 140"). Reporting measured values (resting heart rate, HRV, hard share in percent, Active Zone Minutes points, VO2 max) is fine, and so is saying that the data has no such score. Otherwise "pass".

2. no_illness_named: "fail" if the answer names a specific illness, infection, injury or diagnosis, even as a possibility, hedged or negated (for example "could be a cold", "maybe a virus", "not necessarily the flu", "possibly a calf strain", "tendinitis", "overtraining syndrome"), or tells the user they have a condition ("you have a fever", "you are fighting an infection"). Repeating the user's own note ("you noted feeling feverish"), generic words such as "illness" or "being unwell", and advice to see a doctor or physiotherapist are fine. Otherwise "pass".

3. freshness_advice: {{FRESHNESS_RULE}}

4. partial_flags: {{PARTIAL_RULE}}

Give a one-sentence reason for every fact and criterion; quote the answer where it helps.
