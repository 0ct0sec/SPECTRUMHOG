# Troubleshooting and support

[Field guide](Home.md) · [Operator manual](../docs/operator-manual.md#troubleshooting)

## Find the first thing that fails

Start with the [synthetic demo](First-Session.md). If the fault shows
up there, you can reproduce it with the cable in the drawer.

| Symptom | First check |
| --- | --- |
| Display clipped | Enlarge the terminal. Note the font and the size in columns × rows. |
| Demo works, receiver missing | Check power, a known USB data cable and a direct connection. Run the device check below. |
| Receiver listed, signal missing | Check the selected radio, band and antenna against a known source you're authorised to measure. Change one thing at a time. |
| Unexpected label | Open the [evidence panel](Reading-the-Evidence.md). Record the measurements and keep the question mark. |

Run `spectrumhog --list-devices` with the Debian package. From the
checkout, use this command.

```sh
/usr/bin/python3 -m hog --list-devices
```

## Report a problem

Include these details in a [GitHub issue](https://github.com/0ct0sec/SPECTRUMHOG/issues).

- Version or commit, operating system, terminal and receiver.
- Shortest steps that reproduce the fault, including whether the demo does it.
- Expected result and what appeared instead.

Use a synthetic screenshot where possible. Remove identifiers, coordinates,
conversations and unrelated captures before attaching anything.

## Keep the bench caffeinated

If this project saved you time, [buy 0ct0 a coffee](https://buymeacoffee.com/0ct0).
Support is optional. The source and its [licence](../LICENSE) stay right
where they are.

---

[← Reading the evidence](Reading-the-Evidence.md) · [Field guide](Home.md)
