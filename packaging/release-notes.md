## What's new in 0.34.0

**Film on a tablet, finish on your computer**
- A shoot filmed on one machine can be carried on with on another. On the computer, Studio's Projects page has **Fetch from another device** (needs the next Studio): pick the tablet, and its recordings come over into the same project and parts, with the script, the sound, the takes and which camera rolled when.
- Then put the cameras' cards in the computer. It copies the clips, lines them up and makes the edit, as if the shoot had been filmed there.
- If the tablet goes to sleep part-way, the fetch waits and carries on where it stopped. Fetch again later and only what is missing comes.
- The tablet notes which machine took each recording over. Nothing is removed from it.

**On an iPad**
- Held upright, the buttons over the script no longer cover each other.
- A camera button next to Menu shows a camera beside the script. Its window can be dragged, sized and pinched, takes the shape of its picture, remembers its place and never lies on a button.
- Clips filmed upright give an upright edit.
- When an edit fails, it says first that the recording is safe.

Tried with automatic tests, and the taking over between two stand-in machines on one computer. Not tried yet between a real iPad and a real computer, or with real cameras and cards.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.34.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.34.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.34.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
