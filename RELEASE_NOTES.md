## Hammer5Tools 6.1.0

### SoundEvent Editor
* New Preview Timeline: simulates a sound event locally and shows every
  sound it plays on a timeline, with play, seek, loop, seed and re-roll
* Clicking an event in the Internal explorer previews it locally, without CS2
* CS2 play and stop buttons in the timeline toolbar for in-game checks
* Play position window: listener on a top-down grid with falloff rings, compact icon buttons
* Better preview sound quality and faster first preview of long sounds
* Preview errors show in the timeline instead of pop-ups
* Preview follows the game's sound mix: mixgroup volumes, retrigger timing and radius, distance falloff, randomness and the master compressor
* Smooth fades on stop and no clicks when moving the listener, muting or soloing
* Game `.mp3` sounds decode sample-exact, and converted `.mp3` files loop without gaps
* Much faster opening of large `.vsndevts` files and long looping sounds

<img width="1415" height="883" alt="Soundevent timeline preview" src="https://github.com/user-attachments/assets/18bd7a40-d58a-481d-8996-2e7d6d81279a"/>


### Interface
* Compact title bar: the tabs sit in the window's top row, and the main menu bar is gone
* Each editor keeps its own menus inside its tab
* Mouse wheel over the tabs scrolls the tab row instead of switching editors
* Larger, easier-to-read bottom bar

### Core
* Updated to .NET 11 and ValveResourceFormat 21.2
* The installer now requires the .NET 11 Desktop Runtime and installs it if missing
