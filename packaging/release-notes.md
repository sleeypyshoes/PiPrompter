## What's new in 0.30.0

**An AI you connect in GORILLAGEAR Studio can run a whole voiceover** (this needs the next Studio, 0.19.0)
- It can tell what is really on the prompter's screen, which line it is at, and whether the sound is being recorded, for how long and into which file.
- Starting a read now answers once the sound is being kept, or says why it isn't. It also says when no camera is connected.
- It can choose the microphone, check its level, and change the text size, speed and mirroring.
- After a read it gets the lines to read again and why, how each line's sound is, and the words that were said beside the words in the script. All of that is worked out on this computer, without the internet.
- What it wants a yes for is asked on the prompter and the remote too, not only on Studio's page.
- It can choose which read of a line goes in the edit, start the retakes, go to a line, clear the prompter, and change, rename or delete a script. The script as it was is always kept first, so it can be put back.

**Voiceovers and other recordings of sound alone**
- A part of a Studio project can be a voiceover. The cameras stay off for it, and nothing asks for them.
- A recording with no camera can go all the way to an edit. It is made from the cleaned sound, with the latest good read of each line.

**Mended**
- If the prompter's screen lost its connection while another script was opened, it could go on showing the old one. It now changes to the right script, and checks every few seconds that it is showing it.

Tried with the real prompter and a made-up voice on Linux. Not tried yet with a real voice and microphone, on a Raspberry Pi, or on a real Windows computer or Mac.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.30.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.30.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.30.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
