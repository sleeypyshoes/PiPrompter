## What's new in 0.38.0

**A quiet microphone is caught before the next read**
- If your voice was quiet in the last recording, the prompter and the remote offer to turn the microphone up before you record again, by the amount it needs. Press **Turn it up** or **Not now**.
- The advice to turn the microphone up is right more often. It no longer asks for so much that your loudest words would distort, and a level the Sound page calls good is no longer called quiet afterwards.

**Retakes**
- Reading lines again no longer ends with "Something went wrong (IndexError: list index out of range)".
- A very short line that you read again now counts, even if only one of its words was made out.
- A camera clip stays with its recording when no line in it could be made out, instead of waiting on the card for you to say what it is.

**Lights in a script**
- Change the lights at a word: `[lights: Thunderstorm]` brings on a look you saved in Cameras, `[lights: Thunderstorm, 4 seconds]` fades it in, and `[flash]` is one burst of light. The marks are never read out or counted. Tap one on the remote to try it. It needs Multicam 0.39.0.

**Tablets**
- An iPad's own microphone is called the iPad's, not "This phone's microphone".
- On an iPad held sideways the remote shows one thing at a time, as it does upright, with the script in larger letters.
- An edit that an iPad refused in an older version goes again by itself. Other old failures are shown in plain words. One that can't be made now says why.

**Projects**
- New projects can be kept in a folder you choose in Studio. The ones you have stay where they are. It needs a Studio that offers the choice.

**With an AI, through Studio**
- It can say which screens and remotes are open, with a name for each, what it is, and whether it is awake.
- It is told when the last recording was too quiet, and can offer to turn the microphone up before the next one.

Tried with automatic tests, and on Linux with a made-up voice. Not tried yet with a real microphone, on a real iPad, on Windows, a Mac or a Pi.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.38.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.38.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.38.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
