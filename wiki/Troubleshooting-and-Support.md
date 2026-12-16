# Troubleshooting and support

[Home](Home.md) · [First session](First-Session.md) · [The bench](The-Bench.md)

| Symptom | First comparison |
| --- | --- |
| The terminal layout is clipped | Run the synthetic demo in a larger terminal. Note the terminal, font, and rows × columns if it persists. |
| Demo works; your receiver is missing | Check power, a known data cable and direct USB connection. From the checkout, `/usr/bin/python3 -m hog --list-devices` checks what the app can enumerate. |
| Receiver appears; the signal is missing | Confirm the selected receiver, supported band and antenna against a known source you are authorized to measure. Change one thing at a time. |
| The label is surprising | Record the trace and the evidence panel with synthetic data if possible. Note whether the label was a hypothesis. |

For [a GitHub issue](https://github.com/0ct0sec/SPECTRUMHOG/issues), include revision, OS, terminal, receiver, expected result and the smallest reproducible example. Say whether it happens in the demo. Remove identifiers and coordinates from anything you attach.

## Keep the bench caffeinated

If this project saved you time, [buy 0ct0 a coffee](https://buymeacoffee.com/0ct0). Support is optional. The source and its [license](../LICENSE) stay right where they are.
