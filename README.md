# GP-50 USB reamp

Enable the Valeton GP-50's existing hidden USB reamp setting with a Python script.
USB playback can then pass through the pedal's effects and return to your DAW
over USB. **No firmware patch or flashing is required.**

Without this setting, USB playback is mixed after the effects for monitoring.
The pedal's **REC Mode: Wet** setting selects the recording return; it does not
by itself send USB playback through the effects.

## Requirements

- A Valeton **GP-50**, connected with a USB data cable.
- macOS and Python 3.9 or newer (`python3 --version`). This is a Python script,
  but its MIDI transport uses macOS's built-in CoreMIDI API. Windows and Linux
  are not supported by this script.
- No pip packages, firmware files, Valeton editor or research tools are needed.

One connected GP-50 was tested successfully: MIDI setting readback changed
from off to on, and the owner confirmed the subsequent USB effects/return test
worked. Audio MIDI Setup exposed stereo input/output at **44.1 kHz, 16-bit**.
The installed firmware version was not independently established. The static
analysis used the original GP-50 V1.1.0 firmware; compatibility with every
firmware revision or other Valeton models has not been tested.

## Enable

Download this repository, open Terminal and change to its folder. Close the
Valeton editor and any GP-50 editor browser tabs. Stop DAW playback and lower
monitoring volume before changing routing.

First check the device and record the original value:

```sh
python3 reamp.py read
```

Look for `"reamp_0406": "00"` (off) or `"01"` (on). The command also writes
a timestamped JSON log under `logs/`, including the raw reply. If the read
fails or this field is missing, resolve that before continuing.

Enable and verify:

```sh
python3 reamp.py enable
python3 reamp.py read
```

The final read should show:

```json
{
  "reamp_0406": "01",
  "rec_mode_l_0404": "01",
  "rec_mode_r_0405": "01"
}
```

`enable` changes only the hidden reamp setting. Set **REC Mode L and R to Wet**
on the pedal if either recording value is `00`. Keep REC Level and USB Monitor
Level at usable levels, rather than muted. A displayed **0 dB** means unity
gain, not mute. Use normal preset mode and stop other music/Bluetooth/drum
playback during the first test.

“CoreMIDI accepted send” only means macOS accepted the outgoing message.
The subsequent `read` verifies the pedal's setting; the audio test verifies
that the intended processing actually happens.

## First audio test in Ableton Live

1. Select GP-50 as Live's audio input and output. Enable input/output 1/2
   and use 44.1 kHz. Check that Live has microphone permission in macOS.
2. Play a dry guitar clip to GP-50 output 1/2, starting around **−30 dB**.
3. Record GP-50 input 1/2 onto an empty audio track. Set that return track's
   **Monitor to Off** to prevent feedback through the pedal.
4. Toggle an obvious pedal effect and compare the recorded sound. An input
   meter alone does not prove the signal passed through the effects.
5. Stop playback before switching Live's output back to your Mac headphones
   to listen to the recording.

The mode routes the USB/monitor mix into the effects, so other active backing
audio may also be processed. Physical guitar input is not the intended input
while this alternate mode is selected.

For Live's **External Audio Effect** with separate Mac headphones, create an
Aggregate Device containing the GP-50 and your headphone output in macOS Audio
MIDI Setup. Select that aggregate in Live, identify its actual channel mapping,
send the effect to the GP-50 output pair, and return from its input pair. Route
Live's master to the headphone pair. Channel numbers depend on aggregate order;
do not assume 1/2 or 3/4. Keep the return out of the pedal send, start quietly,
and adjust Hardware Latency after confirming the route. The basic USB effects
test was confirmed; aggregate clocking and latency compensation were not measured.

## Revert

Stop playback, then turn the hidden mode off and verify:

```sh
python3 reamp.py disable
python3 reamp.py read
```

Expect `"reamp_0406": "00"`. This restores the original off setting from the
tested session. If your initial read was already `01`, preserve that original
state instead. No firmware restoration is involved.

Firmware analysis indicates this flag is cleared at initialization and excluded
from the ordinary persistent settings save. Power-cycle behavior has not been
tested; use explicit disable/readback and re-check the mode after reconnecting
or restarting the pedal.

## Troubleshooting and other commands

```sh
python3 reamp.py list       # List MIDI endpoints; sends no message
python3 reamp.py selftest   # Offline packet/layout checks; opens no MIDI ports
python3 reamp.py decode logs/FILE-read.json  # Decode a saved reply offline
```

- **No GP-50 MIDI port:** check the data cable, close editor applications/tabs,
  and run from the macOS Terminal app. The script refuses to select a device
  unless exactly one matching GP-50 input and output are present.
- **No valid reply:** inspect the JSON log. Do not assume the setting changed
  or keep sending commands rapidly. Check `list`, then retry one `read`.
- **Audible USB playback but no return:** verify reamp reads `01`, both REC
  modes are Wet, levels are usable, and Live is actually using the GP-50.
- **No physical-input recording either:** disable reamp and establish ordinary
  guitar-to-USB recording first. This script does not fix unrelated audio-device,
  permissions or DAW configuration problems.
- **Feedback or excessive level:** stop playback, lower volume and correct the
  return/send routing before continuing. Gain effects can raise the return level.

## Protocol and provenance

The script sends vendor SysEx, with each decoded byte encoded as two nibbles
between `F0` and `F7`. Decoded frames contain a CRC-8 byte (polynomial `0x07`,
initial zero), frame count, zero-based frame index, payload length and payload.
The CRC is computed with the checksum byte initially zero.

| Action | Payload bytes |
| --- | --- |
| Read global settings | `12 10` |
| Enable | `11 11 06 04 01 00 01` |
| Disable | `11 11 06 04 01 00 00` |

The write contains little-endian key `0x0406`, little-endian length `1`, then
value `0` or `1`. The exact enable SysEx is:

```text
F0 0D 05 00 01 00 00 00 07 01 01 01 01 00 06 00 04 00 01 00 00 00 01 F7
```

Disable uses checksum nibbles `0D 02` and final value `00` instead. The offline
self-test checks all three complete messages against the original fixtures.
Settings replies are reassembled and checked for CRC, length and frame sequence
before their little-endian key/length/value records are decoded.

Static analysis traced host key `0x0406` through NDS32 RAM `0x20010908`, internal
command `0x1001` selector `2`, and ARM RAM `0x20001bf5`. The ARM audio handler
uses this flag to choose serial PCM before the common effects chain, rather
than adding it afterward as monitor audio. Live readback and the owner's audio
test corroborated that route. No firmware binaries are distributed here.

Research used local copies of [Peppercorn](https://github.com/sfranjou/Peppercorn)
and the [GP-50 Custom Studio sources](https://github.com/MarioSanzRodrigo/gp50-custom-studio)
for architecture and transport cross-checks. This is an independent project,
not an official Valeton feature or supported utility.
