---
description: "Find the operation that fits a goal in plain words (the front door)"
argument-hint: "<goal> [--k N]"
---
# corpus-guide — operation front door

Find the operation that fits a goal written in plain words.

- State the goal; read the ranked operations, the one-line why, and the score:

  ```
  corpus-kb guide "<goal>"
  ```

- List more candidates:

  ```
  corpus-kb guide "<goal>" --k 5
  ```

- The status says resolved, ambiguous, or insufficient. Ambiguous means
  several operations fit; ask which one the user means. Insufficient
  means no operation matched; ask for other words, or run
  `corpus-kb operations` to list every operation.
- The same goal always ranks the same way; the output is stable.
- Exit codes: 0 answered, 1 failed, 3 unavailable.
- All flags: `corpus-kb guide --help`
