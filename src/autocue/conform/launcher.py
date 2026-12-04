"""
What an editor double-clicks in a session folder they have just
downloaded. The timelines name their media by where it lay when they
were written (on the prompter): the launcher finds each file in the
folder as it lies now and writes that in, so the editing program is
never left asking where the media is. Then it opens the project and
shows the one file to import.

Windows first (a .bat holding PowerShell, which every Windows has).
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote, unquote
from xml.sax.saxutils import escape, unescape

PREMIERE_BAT = r'''@echo off
rem Autocue: sets this folder up for Adobe Premiere Pro. Double-click it.
set "AUTOCUE_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$t = [IO.File]::ReadAllText($env:AUTOCUE_SELF); iex $t.Substring($t.LastIndexOf('#POWERSHELL#') + 12)"
echo.
pause
exit /b
#POWERSHELL#
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $env:AUTOCUE_SELF
Write-Host ''
Write-Host 'Autocue: setting up this folder for Premiere Pro'
Write-Host ('  ' + $root)
Write-Host ''

# Every clip and sound file here, by its name. The copies in Session are the prompter's
# working files: one anywhere else is preferred.
$media = @{}
$found = Get-ChildItem -LiteralPath $root -Recurse -File | Where-Object { $_.Extension -match '^\.(mp4|mov|mxf|wav)$' }
foreach ($f in ($found | Sort-Object { $_.FullName -match '[\\/]Session[\\/]' })) {
    if (-not $media.ContainsKey($f.Name)) { $media[$f.Name] = $f.FullName }
}

function ToUrl([string]$path) {
    $parts = $path -replace '\\', '/' -split '/' | Where-Object { $_ -ne '' } | ForEach-Object { [uri]::EscapeDataString($_) }
    return 'file://localhost/' + ($parts -join '/')
}
function XmlText([string]$text) { return $text.Replace('&', '&amp;').Replace('<', '&lt;').Replace('>', '&gt;') }
function PlainText([string]$text) { return $text.Replace('&lt;', '<').Replace('&gt;', '>').Replace('&quot;', '"').Replace('&apos;', "'").Replace('&amp;', '&') }

$script:missing = @{}
$changed = 0
$utf8 = New-Object System.Text.UTF8Encoding($false)
foreach ($xml in (Get-ChildItem -LiteralPath $root -Recurse -File -Filter *.xml)) {
    $text = [IO.File]::ReadAllText($xml.FullName)
    if ($text -notmatch '<xmeml') { continue }
    $new = [regex]::Replace($text, '<pathurl>([^<]*)</pathurl>', [System.Text.RegularExpressions.MatchEvaluator] {
        param($m)
        $name = [uri]::UnescapeDataString(((PlainText $m.Groups[1].Value) -split '/')[-1])
        if ($media.ContainsKey($name)) { return '<pathurl>' + (XmlText (ToUrl $media[$name])) + '</pathurl>' }
        $script:missing[$name] = $true
        return $m.Value
    })
    if ($new -ne $text) { [IO.File]::WriteAllText($xml.FullName, $new, $utf8); $changed++ }
}
Write-Host ("Media found here: {0} files. Timelines pointed at them: {1}." -f $media.Count, $changed)
if ($script:missing.Count) {
    Write-Host ''
    Write-Host 'NOT FOUND in this folder (still downloading, or not sent):' -ForegroundColor Yellow
    $script:missing.Keys | Sort-Object | ForEach-Object { Write-Host ('  ' + $_) -ForegroundColor Yellow }
    Write-Host 'Run this again once they are here.' -ForegroundColor Yellow
}

$import = Get-ChildItem -LiteralPath $root -Recurse -File -Filter '* - Premiere.xml' | Select-Object -First 1
$project = Get-ChildItem -LiteralPath $root -Recurse -File -Filter *.prproj | Where-Object { $_.FullName -notmatch 'Auto-Save' } | Select-Object -First 1
Write-Host ''
if ($project) {
    Write-Host ('Opening the project: ' + $project.Name)
    Start-Process -FilePath $project.FullName
} else {
    Write-Host 'No Premiere project in this folder: open Premiere and make a new one, saved here.'
}
if ($import) {
    Start-Process explorer.exe -ArgumentList ('/select,"' + $import.FullName + '"')
    Write-Host ''
    Write-Host 'Last step, in Premiere: File, Import (Ctrl+I) and choose'
    Write-Host ('  ' + $import.Name) -ForegroundColor Cyan
    Write-Host 'or drag it from the window that has just opened into the Project panel.'
    Write-Host 'It brings in the footage, the sound and both timelines, in their own bins.'
}
'''


MEDIA = (".mp4", ".mov", ".mxf", ".wav")


def url(path: Path) -> str:
    """A file as the editing programs name it."""
    return "file://localhost/" + "/".join(quote(part, safe="") for part in str(path).replace(chr(92), "/").split("/") if part)


def point(root: Path) -> tuple[int, set[str]]:
    """
    What the launcher does, done from Python (after a fetch over the
    network): every timeline in the folder names its media where it now
    lies. Returns how many timelines were changed, and the names of any
    files they want that are not in the folder.
    """
    root = Path(root)
    media: dict[str, Path] = {}
    found = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in MEDIA]
    for path in sorted(found, key=lambda p: ("Session" in p.relative_to(root).parts, str(p))):
        media.setdefault(path.name, path)       # the copies in Session are working files: one anywhere else first
    changed, missing = 0, set()

    def swap(match: re.Match[str]) -> str:
        name = unquote(unescape(match.group(1)).split("/")[-1])
        if name in media:
            return "<pathurl>" + escape(url(media[name].resolve())) + "</pathurl>"
        missing.add(name)
        return match.group(0)
    for xml in root.rglob("*.xml"):
        try:
            text = xml.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "<xmeml" not in text:
            continue
        new = re.sub(r"<pathurl>([^<]*)</pathurl>", swap, text)
        if new != text:
            xml.write_text(new, encoding="utf-8", newline="")
            changed += 1
    return changed, missing


def write(root: Path) -> list[Path]:
    """Put the launchers in a session folder. Returns what was written."""
    target = Path(root) / "Open in Premiere (Windows).bat"
    # A .bat is read by Windows in its own line endings
    target.write_bytes(PREMIERE_BAT.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii"))
    return [target]
