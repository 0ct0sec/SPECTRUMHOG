# Troubleshooting and support

[Field guide](Home.md) · [Operator manual](../docs/operator-manual.md#troubleshooting)

## Find the first thing that fails

Start with the [synthetic demo](First-Session.md). If the fault shows
up there, you can reproduce it with the cable in the drawer. If the
interactive display won't start, try a [text frame](../docs/operator-manual.md#dump-a-frame).
With the package installed, run this in a writable directory. It
overwrites `demo.txt` if that file already exists.

```sh
spectrumhog --demo --frames 12 --size 80x24 --dump demo.txt &&
    cat demo.txt
```

Look for `DEMO` and `PEAK`. That checks the drawing
code. You still need a terminal for the keys and a receiver for real signals.

| Symptom | First check |
| --- | --- |
| Display clipped | Run `stty size` in the same terminal. It prints rows first. Hog needs at least 12 rows and 40 columns. |
| Notice vanished | Press lowercase `l` from the main view. Scroll back through up to 200 events. In builds with [text search](../docs/operator-manual.md#search-help-and-the-event-log), find `UI:` for notices. End resumes following after you leave search. |
| A key in the guide does something else | Close the current panel and check the receiver with F4. [Identify your build](../docs/operator-manual.md#which-copy-is-running) and press `h` in the view you're using. |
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
The serial port command works unchanged. Run each listing separately
from your launch options. Read the output even if the command succeeds.
An empty list can still give a successful exit. To check reception,
reconnect the board and [look for a fresh reading](The-Bench.md#first-live-reading).

For a busy receiver, failed scan or silent speaker, see the
[operator manual](../docs/operator-manual.md#troubleshooting).

## Report a problem

Before you quit, copy the relevant error from `l`. The log lives in RAM.
If settings seem involved, try the [temporary profile](../docs/operator-manual.md#try-a-temporary-profile)
and leave your regular files alone.

For a [GitHub issue](https://github.com/0ct0sec/SPECTRUMHOG/issues), fill
in what you know. Use `dpkg-query -W spectrumhog` for the installed
revision or `git rev-parse --short HEAD` for a checkout.

```text
Host version (F4) and package revision or commit
Operating system, terminal and size (stty size)
Receiver, firmware or driver, and active mode
Launch command and shortest key sequence
Expected result
Actual result and relevant log entry
Does it happen in the demo?
```

Use a synthetic screenshot where possible. Remove identifiers, coordinates,
conversations and unrelated captures before attaching anything. Keep
badge pairing files and network passwords private.

## Keep the bench caffeinated

If this project saved you time, [buy 0ct0 a coffee](https://buymeacoffee.com/0ct0).
Support is optional. The source and its [licence](../LICENSE) stay right
where they are.

---

[← Reading the evidence](Reading-the-Evidence.md) · [Field guide](Home.md)
