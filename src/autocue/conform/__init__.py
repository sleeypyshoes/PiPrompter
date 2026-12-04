"""
Conform: line a session's takes up with the cameras' clips, on the PC.

    autocue-conform <edit folder or zip> [--camera A=<clip or folder>] [--out <folder>]

It finds each take's sound inside the camera's own sound, to the frame,
and writes an edit of the camera clips (XML for Premiere and Resolve)
with subtitles. It does not need the Pi.
"""
