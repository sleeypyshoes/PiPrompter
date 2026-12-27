## What's new in 0.37.0

**Voice control only does what you say to it**
- "Hey Studio" could take ordinary words in a script for a command: "of course" was heard as "pause", and the read stopped. A command is now listened to twice, and counts only if it sounds like one both times and isn't in the script. While you read, "Hey Studio" and the command go together in one breath.
- It is off after this update, even if you had it on. Turn it on in Settings, under Voice control, or in the prompter's own menu under Following the voice. The script follows your voice either way.
- While it is on, the prompter says so. When it does something it shows the words it heard, with an Undo for a few seconds. Settings lists the last ones.

**Reads that end when you do**
- If the last word is missed, or heard as two ("data set" for "dataset"), the read still ends a moment after you stop.
- Lines in another language no longer hold the prompter up. It spots most by itself. To mark one, write [language: Spanish] before the words: it lasts to the end of the paragraph, or until [language: English]. The take is kept.
- "Recording" is shown large for a moment when sound is really being recorded.

**One sound at a time**
- Playing anything stops whatever else was playing, on every screen. Starting or carrying on a read stops all of it.
- While something plays there is a Stop sound button on the prompter and on the remote.
- Listening to a session starts just before your first word, and the bar has a handle to drag. Changing between the original and the cleaned keeps your place.

**Takes**
- Words said twice inside a take are pointed out, and an AI can cut them, or any stumble, out of the take. The recording itself isn't changed, and it can be undone.
- **Good take** on a line that is marked to be read again, or that has no take, keeps it as it is. **Not good after all** puts it back.

**After filming**
- AnySync can switch between your cameras for you: in the pauses, or as your live mix in Multicam did. Any angle can be changed in the editor. It needs AnySync 0.22.0, and is on unless you turn it off in Settings.

**Deleting**
- Deleting a session, script or project only takes it out of the lists. No recording is moved or removed, and Undo brings it back. A project takes its sessions and scripts with it, and brings them back.
- **Delete permanently** is the one thing that removes files. It takes only what PiPrompter made or copied in.
- A script copied from another machine keeps the date it was last changed there.

**With an AI, through Studio**
- It can see nearly every setting, with what it does, and change it.
- For a recording that is in no part, Studio can show how long it is, the first words said, and which script it was read from.

Tried with automatic tests, with made-up voices, and against real recordings of reads. Not tried yet live with a real microphone, on Windows, a Mac or a Pi. The prompter can't tell a voice from the computer's own speakers apart from yours.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.37.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.37.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.37.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
