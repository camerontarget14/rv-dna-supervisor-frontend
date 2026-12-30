> This is a spike to test building on DNA's backend. 

<img width="1133" height="679" alt="Screenshot 2026-12-30 at 11 04 48 AM" src="https://github.com/user-attachments/assets/bb13d778-f01f-4a99-ad89-e0d3ac635f99" />
<img width="1385" height="824" alt="Screenshot 2026-12-30 at 10 44 31 AM" src="https://github.com/user-attachments/assets/d85a0c47-5a6b-40a8-858b-80425bb10266" />
<img width="867" height="492" alt="Screenshot 2026-12-30 at 10 59 04 AM" src="https://github.com/user-attachments/assets/e170cef5-b362-44e7-8ceb-9006b6c188f2" />
<img width="1067" height="833" alt="Screenshot 2026-12-30 at 10 49 37 AM" src="https://github.com/user-attachments/assets/745283d6-bfc3-4ffd-9a97-c101666f0f4a" />
<img width="1367" height="842" alt="Screenshot 2026-12-30 at 10 42 22 AM" src="https://github.com/user-attachments/assets/2716f19d-4049-4361-b702-ecc8304c8081" />

# rv-dna-supervisor-frontend

An RV package that is a front end to
[DNA (Dailies Notes Assistant)](https://github.com/AcademySoftwareFoundation/dna)
for supervisors: review versions opened from production tracking in
[RV](https://github.com/AcademySoftwareFoundation/OpenRV), record the review,
and turn it into notes without leaving RV.

This is a personal project by Cameron Target. It is not an official Academy
Software Foundation project and is not part of DNA or OpenRV.

> **Warning:** sign-in is a placeholder with no real authentication (anyone who can reach the DNA backend can act as anyone), pending [DNA #55](https://github.com/AcademySoftwareFoundation/dna/issues/55); see [Sign-in is a spike](#sign-in-is-a-spike).

## How a review goes

1. Open a playlist in RV from production tracking, and sign in to DNA.
2. **DNA > Start Recording**. Review the versions, talking and drawing.
3. **DNA > Stop Recording**.
4. **DNA > Generate Notes**, then read and edit the notes in the panel.
5. **DNA > Publish...**, and confirm what goes to production tracking.

## The DNA menu

- **Signed in as ...** / **Not signed in**
- **Show: ...** and **Playlist: ...**: the playlist open in RV, which is the
  one DNA reviews into. See [The playlist](#the-playlist).
- **In review: ...**: the version DNA was last told is on screen. See
  [In review](#in-review).
- **Sign In...** / **Sign Out**: Sign In signs you in as the person logged
  in to ShotGrid in this RV, and asks for your email address when RV has
  nobody (see [Sign-in is a spike](#sign-in-is-a-spike)).
- **Start Recording** / **Stop Recording**: see [Recording](#recording).
  While recording, the menu reads **DNA ● REC** and a line says what the
  microphone is doing.
- **Send Unsent Recording to DNA**: shown when a recording is still on this
  computer.
- **Generate Notes**: see [Notes](#notes).
- **Publish...**: see [Publishing](#publishing).
- **Show DNA Panel**: see [The panel](#the-panel).
- **Set DNA Backend URL...**: the address of the DNA API, for example
  `http://localhost:8000`. The DNA web app does not need to be running.

- **Debug mode**: when ticked, RV says over the viewer what it told DNA and
  why a source was skipped. The same lines go to RV's console, prefixed
  `dna_supervisor:`.

The sign-in is kept across RV restarts. Changing the backend URL signs you out.

## The playlist

You do not pick a playlist in the DNA menu. Open one in RV with the
production tracking integration (Screening Room), and DNA follows: the menu
shows its show and name, and changes when you open another.

- A playlist is required: DNA files transcripts, recordings and notes by
  playlist. Until one is open the menu reads **Playlist: none**.
- RV is told about the playlist by Screening Room
  (`sg-version-context-changed`). Media opened another way, a file from disk
  or a single version from a web page, does not set or change it.
- Browsing to a shot or a version keeps the last playlist.
- The playlist is not remembered across RV restarts: open it again.

## In review

As you move through the playlist, RV tells DNA which version is on screen
(`PUT /sessions/{id}/in-review`), on the playlist's own DNA session, which
DNA makes the first time. This is what lets DNA file what is said, and later
what is recorded, under the right version.

- RV looks when the playhead moves onto a different source, when media is
  opened or the view changes, and twice a second besides, so a change that
  RV does not announce is picked up within half a second.
- The version's id comes from what the production tracking integration puts
  on the source (`tracking.info`), then from the search paths in
  `version_id_paths.json`.
- A version that is not on the open playlist is not followed, and RV says
  so once. So is media with no version id, silently.
- While in-review is pinned in the DNA web app, RV is not followed, and RV
  says so once.
- If DNA cannot be reached RV says so once, and carries on trying as you
  move.

## Recording

**DNA > Start Recording** records RV's viewer and this computer's default
microphone, until **Stop Recording**. The viewer is the media, what is drawn
on it, and RV's timeline while that is showing. The panels around it (DNA's,
production tracking's) and RV's toolbars are not recorded.

- The microphone goes live to DNA, which transcribes it against the version
  in review. The recording starts once the microphone is heard and DNA is
  transcribing, which takes a moment (longer the first time after the
  transcription server restarts).
- If there is no microphone, it is silent, or DNA's transcription cannot be
  reached, RV says why and asks whether to record the picture alone. With
  no transcript DNA has nothing to write notes from.
- While recording, each in-review update carries the time the version came
  on screen. When the recording stops RV sends the file to DNA, which cuts
  it into one clip per version reviewed. The upload runs in the background,
  so another recording can start straight away.
- Opening another playlist stops the recording: it belongs to one
  playlist's DNA session. Signing out stops it too.
- A version DNA does not put in review (it is not on the playlist, or
  in-review is pinned) gets no clip and no transcript of its own.

The video is 24 frames a second, at most 1920 pixels wide, H.264, in
`~/.dna/recordings/supervisor`, and deleted once DNA has it. If the upload
fails, or RV is closed while recording, the file stays there and
**Send Unsent Recording to DNA** sends it later. If the viewer changes size
while recording (the window is resized, or a panel is), the picture is letterboxed to the size it started at.

DNA records a session once at a time. If RV crashed or was killed while
recording, DNA still has that recording as under way; the next
**Start Recording** tells DNA it is over before starting the new one.

What it needs:

- The DNA server must have recording (`DNA_ENABLE_AV_RECORDING`) and, for
  the transcript, in-room transcription
  (`DNA_ENABLE_IN_ROOM_TRANSCRIPTION`) switched on.
- This computer needs [ffmpeg](https://ffmpeg.org). RV looks on the `PATH`
  and in `/opt/homebrew/bin`, `/usr/local/bin` and `/usr/bin`; set the
  `DNA_FFMPEG` environment variable to use one somewhere else.
- On macOS, RV must be allowed to use the microphone, and macOS only asks
  for apps that declare a reason. An RV build whose `Info.plist` has no
  `NSMicrophoneUsageDescription` is given silence without a prompt. Add
  the key once per install, restart RV, and allow the microphone when
  asked:

  ```sh
  /usr/libexec/PlistBuddy -c "Add :NSMicrophoneUsageDescription string \
    'RV records your microphone for DNA review recordings and transcription.'" \
    /Applications/RV.app/Contents/Info.plist
  ```

## The panel

**DNA > Show DNA Panel** docks a panel on the right of RV's window. At the
top it says which playlist and version DNA has, and whether RV is recording.
Below is the transcript of the version in review, and only that one: it
changes as you move to another version.

- What is said while recording appears as DNA transcribes it. Words still
  being spoken show in grey until DNA settles them.
- What DNA already has for the version on this playlist (an earlier review,
  or a correction made in the DNA web app) is shown too.
- Each version's transcript is kept as you move between versions and while
  the panel is hidden, and starts again when another playlist is opened.

The panel is not in the recording: only RV's viewer is.

### Recordings tab

The clips DNA holds of the version on screen: a thumbnail, the clip's name,
its length and whether it has been published. A line above them counts the
clips still to publish on other versions. A recording being made, on its way
to DNA, or left unsent on this computer is called out at the top, since its
clips are not in DNA yet. The list is read again when a recording has been
sent, after publishing, and on Refresh. Clips cannot be played back here.

## Notes

**DNA > Generate Notes** (also a button on the panel's **Notes** tab)
prepares a draft note for each version you have looked at since opening the
playlist:

- DNA writes the note from the version's transcript, using your note prompt
  from the DNA web app, or the server's.
- The frames you drew on are added to the note as pictures. See
  [Annotated frames](#annotated-frames).
- A version with no transcript gets no text, and one with neither a
  transcript nor a drawing gets no note.
- A note that already has text is never written over. To have DNA write it
  again, empty its text and choose Generate Notes again.

The notes are written in the background, one at a time; the menu and the
tab say how many are to go. Nothing is published: they are drafts in DNA,
the same ones the DNA web app shows.

The **Notes** tab shows the draft note of the version in review, and only
that one, with its pictures under the text; it changes as you move to
another version, and a line above says how many notes there are on other
versions. Edit the text there: it is saved to DNA a moment after you stop
typing, and when you move to another version. A draft you already had for
the version on this playlist shows too.

A published note stays in the tab, marked as published. Editing it makes it
a draft again, and publishing again updates the note in production
tracking.

### Notes written as you go

When you move on from a version that has a transcript and no note, DNA writes
its note once the last of what was said over it is in, as Generate Notes would, so it is waiting when
you come back to it. A version with a note already is left alone. Generate
Notes still prepares every version that is missing one, the version on screen
included.

Stopping the recording does the same for the version on screen, which is
usually the last of the review and so is never moved on from.

### Annotated frames

The **Annotate** button on the Notes tab turns RV's annotation tool on and
off (the same as **Tools > Annotation**). RV's drawing tools open as a
window of their own at the right of the picture, which you can move
anywhere.

When you draw on a frame of the version in review and leave the drawing
alone for a moment, RV takes a picture of the viewer, drawing included, and
shows it under the version's note.

- The **x** in the corner of a picture takes it off the note, and out of
  DNA if it was already there. The drawing itself stays in RV; drawing on
  that frame again pictures it again.

- Drawing on the same frame again replaces its picture. Undoing or clearing
  the drawing drops it.
- The picture is of what the viewer shows at that moment, at the viewer's
  size, with any overlays that are on.
- If you move to another frame within half a second of finishing a
  drawing, that frame is not pictured: go back and touch the drawing.
- Pictures are kept on this computer until Generate Notes sends them to
  DNA, and are forgotten when another playlist is opened or RV is closed.

### Drawings through the review

Production tracking's review package loads a version afresh each time it is
chosen, without what was drawn on it. DNA keeps each version's drawings as
they are made and puts them back when the version is loaded again, for as
long as the playlist stays open. It also tells that package the drawings are
looked after, so it does not warn of unsaved annotations on the way out. That
package's own upload of annotated frames to a note no longer sees them as
waiting.

## Publishing

Nothing leaves DNA until you choose **DNA > Publish...** and confirm. The
dialog has a row for each version of the review that has something to
publish, and a tick for each thing it has:

- **Note**: the draft note, with its annotated frames attached. It is
  created in production tracking as you.
- **Transcript**: what was said about the version, to the transcript
  entity the DNA server is set up with.
- **Recording**: the version's clips that are not published yet, linked
  from that same entity.

Untick anything that should stay in DNA for now, then **Publish**. Each
version is published in the background, transcript first, then the clips,
then the note, so that the clips and the note are linked to the transcript.
When it is done RV lists how each part went; a part that fails does not
stop the others, and can be published again later.

- No version status is changed.
- Publishing is refused while recording, while a recording is still being
  sent to DNA, and while notes are being prepared.
- A transcript that has not changed since it was last published is left as
  it is, and clips already published are not sent again, so publishing
  twice is safe.
- Transcript publishing must be switched on on the DNA server
  (`DNA_ENABLE_TRANSCRIPT_PUBLISH`), and recording for the clips.

## Sign-in is a spike

Sign In takes the email address of the ShotGrid user from RV's ShotGrid
toolkit integration, so there is usually nothing to type. It asks for an
email address instead when RV has no toolkit integration, nobody is logged
in, ShotGrid cannot be asked, or DNA does not know that address.

Either way, DNA is only told an email address, with no password and no proof
that it came from ShotGrid. It only works against a DNA
backend running with `AUTH_PROVIDER=none`, which trusts the email it is sent:
anyone who can reach that backend can act as anyone. Run it on a network you
trust. This will be replaced once DNA's authentication is settled
([DNA #55](https://github.com/AcademySoftwareFoundation/dna/issues/55)); a backend
using Google sign-in refuses it.

Apart from that one lookup of your email address, this package does not
talk to production tracking. The backend does, with the credentials it is
configured with.

## Requirements

- RV or OpenRV built with Qt 6 and PySide6, with the production tracking
  integration that provides Screening Room.
- A running DNA backend with `AUTH_PROVIDER=none`.

Do not load this package together with the `rv-dna` package: both add a
**DNA** menu.

## Install

```sh
make install                                        # uses /Applications/RV.app
make install RV_APP=/Applications/OpenRV/RV.app     # a different RV install
```

Then tick **Load** next to **DNA Supervisor** in RV under
**Preferences > Packages** and restart RV.

## Tests

```sh
make test RV_APP=/Applications/OpenRV/RV.app
```

## License

Open source under the [Apache License 2.0](LICENSE).
