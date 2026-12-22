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

from .cameras import pick

# The start of each launcher: it finds every media file in the folder and
# points the timelines at them. @APP@ is the program it is for.
_POINT = r'''@echo off
rem Autocue: sets this folder up for Adobe @APP@. Double-click it.
set "AUTOCUE_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$t = [IO.File]::ReadAllText($env:AUTOCUE_SELF); iex $t.Substring($t.LastIndexOf('#POWERSHELL#') + 12)"
echo.
pause
exit /b
#POWERSHELL#
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $env:AUTOCUE_SELF
Write-Host ''
Write-Host 'Autocue: setting up this folder for @APP@'
Write-Host ('  ' + $root)
Write-Host ''

# Every clip and sound file here, by its name. The copies in Session are the prompter's
# working files: one anywhere else is preferred.
$media = @{}
$found = Get-ChildItem -LiteralPath $root -Recurse -File | Where-Object { $_.Extension -match '^\.(mp4|mov|mxf|wav)$' }
foreach ($f in ($found | Sort-Object { $_.FullName -match '[\\/]Session[\\/]' })) {
    if (-not $media.ContainsKey($f.Name)) { $media[$f.Name] = New-Object System.Collections.ArrayList }
    [void]$media[$f.Name].Add($f.FullName)
}
# Two cameras can each have a C0001.MP4: the one meant lies in its own camera's folder
function Pick([string]$folder, $found) {
    $rest = @()
    $named = $null
    foreach ($path in $found) {
        $parts = (Split-Path -Parent $path).Substring($root.Length) -split '[\\/]'
        if ($parts -contains $folder) { return $path }
        if ($parts | Where-Object { $_.EndsWith('(' + $folder + ')') }) { if (-not $named) { $named = $path } } else { $rest += $path }
    }
    if ($named) { return $named }
    if ($rest.Count) { return $rest[0] }
    return @($found)[0]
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
        $was = @((PlainText $m.Groups[1].Value) -split '/' | ForEach-Object { [uri]::UnescapeDataString($_) } | Where-Object { $_ -ne 'Proxy' })
        $name = $was[-1]
        $folder = if ($was.Count -gt 1) { $was[-2] } else { '' }
        if ($media.ContainsKey($name)) { return '<pathurl>' + (XmlText (ToUrl (Pick $folder $media[$name]))) + '</pathurl>' }
        $script:missing[$name] = $true
        return $m.Value
    })
    if ($new -ne $text) { [IO.File]::WriteAllText($xml.FullName, $new, $utf8); $changed++ }
}
Write-Host ("Media found here: {0} files. Timelines pointed at them: {1}." -f @($found).Count, $changed)
if ($script:missing.Count) {
    Write-Host ''
    Write-Host 'NOT FOUND in this folder (still downloading, or not sent):' -ForegroundColor Yellow
    $script:missing.Keys | Sort-Object | ForEach-Object { Write-Host ('  ' + $_) -ForegroundColor Yellow }
    Write-Host 'Run this again once they are here.' -ForegroundColor Yellow
}
'''

PREMIERE_BAT = _POINT.replace("@APP@", "Premiere Pro") + r'''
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

# A voiceover (audio mode): the Cutdown opened in the newest Audition there is
AUDITION_BAT = _POINT.replace("@APP@", "Audition") + r'''
$cut = Get-ChildItem -LiteralPath $root -File -Filter '* - Audition.xml' | Select-Object -First 1
$programs = if ($env:AUTOCUE_PROGRAMS) { $env:AUTOCUE_PROGRAMS } else { $env:ProgramFiles }    # the tests' stand-in, if any
$app = Get-ChildItem -LiteralPath (Join-Path $programs 'Adobe') -Directory -Filter 'Adobe Audition*' -ErrorAction SilentlyContinue |
    Sort-Object Name -Descending | ForEach-Object { Join-Path $_.FullName 'Adobe Audition.exe' } |
    Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
Write-Host ''
if (-not $cut) {
    Write-Host 'No "... - Audition.xml" in this folder: is the download finished?' -ForegroundColor Yellow
} elseif ($app) {
    Write-Host ('Opening in ' + (Split-Path -Leaf (Split-Path -Parent $app)) + ': ' + $cut.Name)
    Start-Process -FilePath $app -ArgumentList ('"' + $cut.FullName + '"')
    Write-Host ''
    Write-Host 'If Audition opens with nothing in it: File, Open (Ctrl+O) and choose'
    Write-Host ('  ' + $cut.Name) -ForegroundColor Cyan
} else {
    Start-Process explorer.exe -ArgumentList ('/select,"' + $cut.FullName + '"')
    Write-Host 'Audition was not found in Program Files. Open it, then File, Open and choose'
    Write-Host ('  ' + $cut.Name) -ForegroundColor Cyan
}
Write-Host ''
Write-Host 'Track 1 is the clean sound, track 2 the raw (switched off).'
Write-Host '"... - Takes.xml" opens every run whole, with a marker on each take.'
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
    media: dict[str, list[tuple[str, Path]]] = {}
    found = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in MEDIA]
    for path in sorted(found, key=lambda p: ("Session" in p.relative_to(root).parts, str(p))):
        # The copies in Session are working files: one anywhere else first
        media.setdefault(path.name, []).append((path.parent.relative_to(root).as_posix(), path))
    changed, missing = 0, set()

    def swap(match: re.Match[str]) -> str:
        *above, name = [unquote(part) for part in unescape(match.group(1)).split("/")]
        if name in media:
            # Two cameras can each have a C0001.MP4: the one meant is in its own camera's folder
            folder = next((part for part in reversed(above) if part != "Proxy"), "")
            return "<pathurl>" + escape(url(pick(folder, media[name]).resolve())) + "</pathurl>"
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


def write(root: Path, audition: bool = False) -> list[Path]:
    """Put the launcher in a session folder (Premiere's, or Audition's for a voiceover). Returns what was written."""
    target = Path(root) / ("Open in Audition (Windows).bat" if audition else "Open in Premiere (Windows).bat")
    text = AUDITION_BAT if audition else PREMIERE_BAT
    # A .bat is read by Windows in its own line endings
    target.write_bytes(text.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii"))
    return [target]
