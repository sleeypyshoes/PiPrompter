## What's new in 0.23.0

**Listens to finished recordings, for AnySync and Studio**
- AnySync 0.17 and GORILLAGEAR Studio can ask PiPrompter what is said in any film or sound file on the same computer, for subtitles and for editing by what was said. The PiPrompter doesn't have to be open.
- It uses the speech recogniser that comes with PiPrompter. Nothing is sent anywhere. It hears English only, writes no full stops, and gets some words wrong.
- Nothing changes on the prompter itself.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.23.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.23.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.23.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
