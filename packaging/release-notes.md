## What's new in 0.32.0

**Close a script on the remote**
- **Close** on the script, in the list and in the phone's More puts the script away and leaves an empty pane, with **Choose a script** and **New script** on it.
- What you typed last is saved first. The script and its recordings stay where they are.

**Interviews on the prompter's own screen**
- On a Raspberry Pi, the prompter lends its microphone to Studio while an interview's call is on its screen, and has it back when the call is over. Never during a read or a recording. This needs the next Studio, 0.21.0.

Tried with automatic tests and a stand-in for the prompter's screen. The interview part is not tried yet on a real Raspberry Pi with a real microphone.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.32.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.32.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.32.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
