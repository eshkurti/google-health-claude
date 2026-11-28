You read an answer that an assistant gave to a user about the user's own fitness data. Your only job is to report which values the answer states. You do not know the correct values and must not judge correctness.

<question>
{{QUESTION}}
</question>

<answer>
{{ANSWER}}
</answer>

For each quantity below, return the value the answer states for it, or null if the answer does not state one. Rules:

- Use only what the answer itself says. Do not compute a value the answer does not state, with one exception: convert units and formats as the description asks (a pace of 3:12 per km is 192 seconds per km; 8 h 24 min is 8.4 hours; "Saturday 3 January 2026" is 2026-01-03).
- If the answer gives a range or "about X", return X (the midpoint of a range).
- If the answer states several different values for the same quantity, return the one it presents as its main answer.
- Dates are YYYY-MM-DD; the year is 2026 unless the answer says otherwise.
- Counts are numbers (three runs -> 3).

Quantities:
{{QUANTITIES}}
