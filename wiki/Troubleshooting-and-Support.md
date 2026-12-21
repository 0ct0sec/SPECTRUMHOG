# Troubleshooting and support

[Field guide](Home.md) · [Operator manual](../docs/operator-manual.md#troubleshooting)

## Find the first thing that fails

Start with the [synthetic demo](First-Session.md). If the fault shows
up there, you can reproduce it with the cable in the drawer.

| Symptom | First check |
| --- | --- |
| Display clipped | Run `stty size` in the same terminal. It prints rows first. Hog needs at least 12 rows and 40 columns. |
| Notice vanished | Press lowercase `l` from the main view. The log keeps up to 200 events. In the checkout, [search for `UI:`](../docs/operator-manual.md#search-help-and-the-event-log) to find recent notices. |
| Demo works, receiver missing | Check power and try a known USB data cable. Then [check the receiver](#check-the-receiver). |
| Receiver listed, signal missing | Check the selected radio, band and antenna against a known source you're authorised to measure. Change one thing at a time. |
| Unexpected label | Open the [evidence panel](Reading-the-Evidence.md). Record the measurements and keep the question mark. |

## Check the receiver

We spent a while waiting for the C5 to turn up in the RTL-SDR list.
It's been remarkably consistent about being a C5.

| Receiver | Run with the Debian package | Look for |
| --- | --- | --- |
| AIO v2 | `spectrumhog --list-devices` | An RTL-SDR index. If the list is empty, check the SDR power rail. |
| AC1200 | `spectrumhog --list-wifi` | An interface and driver. Check USB power and `mt7921u` if the card is missing. |
| XIAO ESP32-C5 | `/usr/bin/python3 -m serial.tools.list_ports 303A:1001` | An Espressif serial port. Several boards share that USB ID. Unplug the C5 with hog closed and check which port goes away. |

From the checkout, replace `spectrumhog` with `/usr/bin/python3 -m hog`.
The serial port command works unchanged. A listing tells you what USB
can see. To check reception, reconnect the board, start hog and look for
a fresh reading on the [right receiver](The-Bench.md).

For a busy receiver, failed scan or silent speaker, see the
[operator manual](../docs/operator-manual.md#troubleshooting).

## Report a problem

Include these details in a [GitHub issue](https://github.com/0ct0sec/SPECTRUMHOG/issues).

- Host version from `F4`, operating system, terminal and receiver.
  Add `dpkg-query -W spectrumhog` for the installed package or
  `git rev-parse --short HEAD` for a checkout.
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
