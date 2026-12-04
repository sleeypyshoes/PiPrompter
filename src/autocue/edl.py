# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""
The read as an edit: a Final Cut Pro 7 XML sequence (xmeml), which Premiere
and DaVinci Resolve both import. One audio track holds the kept pieces of
the take to use of each line, in script order, end to end; each piece points
into that take's WAV file, which carries its time of day as timecode so it
can be lined up with camera footage shot on the same clock.
"""

from __future__ import annotations

from typing import Any
from xml.sax.saxutils import escape


def rate_xml(fps: float) -> str:
    ntsc = abs(fps - round(fps)) > 0.01
    return f"<rate><timebase>{round(fps)}</timebase><ntsc>{'TRUE' if ntsc else 'FALSE'}</ntsc></rate>"


def xmeml(name: str, fps: float, pieces: list[dict[str, Any]]) -> str:
    """
    pieces: in order, each with `name`, `file` (as the editor will find it),
    `file_seconds`, `file_tc` (time of day the file starts, seconds since
    midnight), `sample_rate`, and `start`/`end` (seconds into the file).
    """
    rate = rate_xml(fps)

    def frames(seconds: float) -> int:
        return max(0, round(seconds * fps))

    def tc(seconds: float) -> str:
        total = frames(seconds)
        base = round(fps)
        return "%02d:%02d:%02d:%02d" % (total // (base * 3600) % 24, total // (base * 60) % 60,
                                        total // base % 60, total % base)

    items, at, seen = [], 0, {}
    for n, piece in enumerate(pieces, start=1):
        first, last = frames(piece["start"]), frames(piece["end"])
        if last <= first:
            continue
        if piece["file"] in seen:
            file_xml = f'<file id="{seen[piece["file"]]}"/>'
        else:
            seen[piece["file"]] = f"file-{len(seen) + 1}"
            file_xml = (
                f'<file id="{seen[piece["file"]]}"><name>{escape(piece["file"])}</name>'
                f'<pathurl>{escape(piece["file"])}</pathurl>{rate}'
                f'<duration>{frames(piece["file_seconds"])}</duration>'
                f'<timecode>{rate}<string>{tc(piece["file_tc"])}</string>'
                f'<frame>{frames(piece["file_tc"])}</frame><displayformat>NDF</displayformat></timecode>'
                f'<media><audio><samplecharacteristics><depth>{piece.get("depth", 16)}</depth>'
                f'<samplerate>{piece["sample_rate"]}</samplerate></samplecharacteristics>'
                f'<channelcount>1</channelcount></audio></media></file>')
        items.append(
            f'<clipitem id="clipitem-{n}"><name>{escape(piece["name"])}</name>'
            f'<duration>{frames(piece["file_seconds"])}</duration>{rate}'
            f'<start>{at}</start><end>{at + last - first}</end><in>{first}</in><out>{last}</out>'
            f'{file_xml}<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack>'
            f'</clipitem>')
        at += last - first
    sample_rate = pieces[0]["sample_rate"] if pieces else 48000
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'
            f'<sequence id="sequence-1"><name>{escape(name)}</name><duration>{at}</duration>{rate}'
            f'<timecode>{rate}<string>00:00:00:00</string><frame>0</frame>'
            f'<displayformat>NDF</displayformat></timecode>'
            f'<media><video><format><samplecharacteristics>{rate}<width>1920</width><height>1080</height>'
            f'<pixelaspectratio>square</pixelaspectratio></samplecharacteristics></format><track/></video>'
            f'<audio><numOutputChannels>1</numOutputChannels><format><samplecharacteristics><depth>16</depth>'
            f'<samplerate>{sample_rate}</samplerate></samplecharacteristics></format>'
            f'<track>{"".join(items)}</track></audio></media></sequence></xmeml>\n')
