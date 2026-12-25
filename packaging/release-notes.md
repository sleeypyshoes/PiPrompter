## What's new in 0.20.0

**Voice control: say "Hey Studio"**
- With your hands full, say "Hey Studio" and then: start, stop, fresh take, take that again, pause, carry on, freestyle, new project, open a project or open a script. What it heard shows on the prompter.
- It's off until you turn it on: Settings, Voice, Voice control. It needs no internet and no AI, and nothing you say can delete or upload anything.
- It has been tried with made-up voices only, not yet with a real microphone. "Stop" and "start" sound alike, so "start" isn't listened for while you record.

**For GORILLAGEAR Studio**
- An AI you connect in Studio can list, add and open scripts, and with Studio's next version run the prompter and start a project.

**Fixed**
- When a phone or computer asks to come in, a game controller can now choose Allow or Not now on the prompter's own screen. B is Not now.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.20.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.20.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.20.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
