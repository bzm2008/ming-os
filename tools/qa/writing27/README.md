# Offline writing regression

The regular workflow uses only the account created by the Debian 13 lab and
the defaults staged by `/ime/install.py`. Each case gets its own HOME, Xvfb,
session bus and Fcitx process. A readback after the first punctuation sequence
checks the installed preedit and punctuation options. No configuration override
is applied to a regular case.

Each editor starts once with a plain comma first and once with a cancelled
`shi` composition first. Both launches repeat the cancellation, check the
unchanged text, compare the comma with a plain commit, type a mixed Chinese
sentence, and check the decimal point after a digit. The Qt undo case has a
separate session so undo cannot warm up the first punctuation test. The two
other Firefox launches vary typing pace and switch out of Pinyin and back.
The result of each launch is independent. Every regular JSON must pass.

## Earlier observations

| Run | What the offline Firefox page showed |
| --- | --- |
| [1](https://github.com/bzm2008/ming-os/actions/runs/51928365896) | First comma after cancelling the spelling appeared half-width. The three native editors passed their original checks. |
| [2](https://github.com/bzm2008/ming-os/actions/runs/51929432813) | Pinyin remained active after cancellation. The next ordinary comma was full-width. |
| [3](https://github.com/bzm2008/ming-os/actions/runs/51929900772) | The warmed-up trials passed the comma check. Disabling half-width after digits broke decimals. An invalid enum prevented the remaining comparisons. |
| [4](https://github.com/bzm2008/ming-os/actions/runs/51930508598) | Independent cold starts exposed a first-comma difference even without cancellation. |

The fourth run used the following independent Firefox configurations. The
ordinary comma and repeated cancellation were full-width in every session.

| Fourth-run case | First comma | After digit |
| --- | --- | --- |
| Composing pinyin | ASCII | ASCII |
| Ordinary pace | ASCII | ASCII |
| Comma before any cancellation | ASCII | ASCII |
| Switch off and back after Escape | Full-width | ASCII |
| Commit preview | Full-width | ASCII |
| Cursor at end | ASCII | ASCII |
| Do not show | Full-width | ASCII |
| Disable half-width after Latin and digits | Full-width | Full-width |

To rerun those eight historical comparisons, pass
`-e MING_WRITING_CONTROLS=1` to the workflow's isolated Docker invocation with
a fresh proof directory. This selects **only** the controls and prefixes every
result with `control-`. A failed control retains its failure status and yields
a nonzero exit. Historical observations are independent of the current grade.
