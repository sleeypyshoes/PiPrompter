## What's new in 0.22.0

**Write a script on the prompter itself**
- The library has a New script button. Give it a name, type or paste the words, and it's ready to read. It works with a game controller, touch, a mouse or a keyboard.
- Cancel by mistake and what you typed is still there when you press New script again.
- The on-screen keyboard takes pasted text.

**Studio is the way in**
- With a new enough GORILLAGEAR Studio running, the address and code on the front page open Studio. The remote is one press away there.
- The front page and the remote have a Home button back to Studio.
- Without Studio, the address and code open the remote, as before. PiPrompter's own address keeps working either way.

**The same look as GORILLAGEAR Studio**
- The front page, remote, settings and script editor use Studio's titles, buttons and panels.
- The front page has more room: the script's title no longer sits close to Prompter / Multicam and the line above it.

**Prompter or remote, from the same window**
- The front page has a Remote button, and the remote has a Prompter button, so on a computer you can go back and forth. Starting a read from the remote brings the prompter back in the prompter's own window.
- Going to the prompter from another computer opens it as an extra screen. It doesn't change what the first screen shows.

**Fixed**
- On Windows and Mac, a read can be played back on The Read. It said "Couldn't play: The system cannot find the file specified".
- Hearing the microphone live and the test sound work on Windows and Mac too, through whatever the computer is playing sound on. A sound output was opened on GitHub's Macs. It hasn't been heard on a real Windows PC yet.
- When a phone or computer asks to come in, a game controller can now choose Allow or Not now on the prompter's own screen. B is Not now.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.22.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.22.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.22.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
