## What's new in 0.35.0

**Podcasts: a microphone each**
- PiPrompter can record several people in a room at once, from one sound box with an input for each microphone. Everyone gets a file of their own, all exactly in step.
- It works out who is talking, so Multicam's Auto can go to their camera (needs Multicam 0.35.0).
- Afterwards it makes a sound-only version, an .m4a file, with chapters and your own music at the start and end.
- You use it from the Podcast page of Studio (needs the next Studio).
- One box only: separate USB microphones each keep their own time and would drift apart.

**Your projects on every device**
- With Studio's Your projects on every device turned on (needs the next Studio), your projects and parts are kept in your own Google Drive, and the scripts in them come along too. A script changed on two devices at once stays as it is on each.
- Tried with stand-in machines and a stand-in Drive only, not yet with the real Google Drive.

Podcasts were tried with automatic tests, and with a made-up four-microphone box and made-up cameras on one Linux computer. Not tried yet with a real box, or on a Pi, Windows or a Mac.

## Also new since 0.32.0

**Takes with the whole of their line**
- A saved take has all the words of its line. Before, some began a word late or ended early, and a line could be flagged as not read when it had been.
- When you start a line, stop and start it again, the first go is kept apart as a false start.
- A line of one or two words counts once you have said it. During retakes it no longer gets stuck.

**Correct a recording with Claude** (needs Studio 0.22.0)
- Ask Claude to fit takes to what was said, move the start or end of one, join two, split one, or change whether a line is to be read again. The recording itself is never changed, and each correction can be undone.
- Claude can play a recording back through the computer's speakers: all of it, one line, or one take.
- You can go back to an earlier line during retakes.
- A project that is only on the prompter can be deleted, and put back. Its scripts and recordings stay.

**Sound**
- A recording made for its sound alone is cleaned before its edit is made, unless you have turned cleaning off.
- The microphone check says when you are a little quiet.

**Add a device**
- One button on the remote and on the prompter's front page shows the PIN in large figures, the address and a code to scan. It hides again after a minute.
- When a device asks Studio to come in, the Allow card shows on the prompter's screen too. This needs Studio 0.22.0.

**Projects and recordings**
- Recordings show in Studio again after its list of folders was lost.
- A new project no longer takes over an old one with the same name.

Tried with automatic tests, and against the words of two real recordings that had been cut wrong. Correcting, playing back, cleaning and the edit were tried from Claude's side with Studio, on Linux with a computer's voice. Not tried yet on Windows, a Mac or a Raspberry Pi.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.35.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.35.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.35.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
