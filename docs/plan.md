# Agent Development Prompt — Animation Factory

## 1. Project Overview

Build a professional desktop application named **Animation Factory** using Python and Flet.

The application automates the conversion of AI-generated character animation images into production-ready 2D game animation assets for Godot Engine 4.

The application must support a complete workflow:

1. Import AI-generated animation sheets or individual frames.
2. Organize frames into animation sequences.
3. Automatically detect and extract individual frames.
4. Remove backgrounds and generate transparent PNG images.
5. Normalize frame dimensions and character positioning.
6. Detect and correct alignment inconsistencies.
7. Preview animations in real time.
8. Allow manual frame correction and reordering.
9. Generate optimized sprite sheets.
10. Export Godot-compatible animation assets and metadata.

The application must be designed as a reusable production tool, not a one-off script for a single character.

---

## 2. Technology Stack

### Core

- Python 3.12+
- Flet for the desktop UI.
- uv for Python project and dependency management.
- Pillow for image processing.
- OpenCV for image analysis and frame detection.
- NumPy for image operations.
- rembg as an optional background removal engine.
- Pydantic for configuration and data validation.

### Architecture

Use a modular, feature-based architecture.

Do not put the entire application into one Python file.

Do not introduce unnecessary frameworks, microservices, or infrastructure.

### Project Management

Use uv exclusively for dependency management.

Requirements:

- Initialize the project using `uv init`.
- Install dependencies using `uv add`.
- Maintain `pyproject.toml` and `uv.lock`.
- Use `uv run` to execute the application.
- Support reproducible installations.
- Never use pip directly for project dependency management.
- Do not require Conda or Docker.

---

## 3. Application Interface

Create a modern, professional desktop application using Flet.

### Design Direction

The interface should feel like a professional game development production tool.

Requirements:

- Dark professional interface.
- Clean typography.
- Consistent spacing.
- Professional icons.
- Clear visual hierarchy.
- Responsive layouts.
- Resizable panels.
- Drag and drop support where practical.
- Proper loading indicators.
- Progress bars for long-running operations.
- Clear error messages.
- No unnecessary animations or decorative UI elements.

### Main Navigation

Create the following sections:

1. Dashboard
2. Characters
3. Animation Studio
4. Frame Editor
5. Sprite Sheet Generator
6. Godot Export
7. Settings

### Dashboard

Display:

- Total characters.
- Total animations.
- Total processed frames.
- Pending processing jobs.
- Recent projects.
- Recent exports.
- Processing status.

---

## 4. Project Management

Users must be able to create and manage multiple game projects.

Each project should contain:

- Project name.
- Project directory.
- Target game engine.
- Default frame dimensions.
- Default animation FPS.
- Default export format.
- Character definitions.

Support:

- Create project.
- Open project.
- Save project.
- Duplicate project.
- Import existing project.
- Recent projects.

All project information must persist between application sessions.

Use JSON for portable project configuration and metadata.

---

## 5. Character Management

Each character must have a dedicated workspace.

Character information:

- Character name.
- Character ID.
- Reference image.
- Character description.
- Art style.
- Default dimensions.
- Pivot configuration.
- Animation list.

Support importing multiple character reference images.

The reference images must be available during the entire animation production process.

Do not modify original reference images.

---

## 6. Animation Management

Each character can contain multiple independent animations.

Default animation presets:

- Idle
- Walk
- Run
- Jump
- Fall
- Land
- Attack
- Heavy Attack
- Dash
- Hit
- Death
- Climb
- Block
- Dodge

Allow users to:

- Create custom animations.
- Rename animations.
- Delete animations.
- Duplicate animations.
- Set FPS per animation.
- Enable or disable looping.
- Configure animation playback direction.
- Define animation frame order.

Each animation must have its own configuration.

---

## 7. Image Import System

Support:

- PNG
- JPG
- JPEG
- WEBP
- TIFF

Allow two import modes:

### Mode A: Sprite Sheet

Import a single image containing multiple animation frames.

Provide:

- Automatic grid detection.
- Manual column and row configuration.
- Cell dimensions.
- Frame spacing.
- Outer margins.
- Transparent padding detection.

### Mode B: Individual Images

Import multiple images representing individual frames.

Support:

- Multi-file selection.
- Folder import.
- Drag and drop.
- Automatic filename sorting.
- Manual frame ordering.

Never assume that all sprite sheets use equal-sized grids.

Provide manual overrides whenever automatic detection fails.

---

## 8. Frame Extraction Engine

Build a dedicated image-processing module.

Responsibilities:

1. Detect frame boundaries.
2. Extract individual frames.
3. Remove unnecessary transparent margins.
4. Preserve original image quality.
5. Detect empty frames.
6. Detect duplicate frames.
7. Validate frame dimensions.
8. Preserve frame ordering.

The extraction system must support:

- Grid-based extraction.
- Connected-component detection.
- Alpha-channel detection.
- Manually defined frame regions.

Do not silently discard any frame.

Show extraction results before accepting them.

---

## 9. Background Removal

Provide optional background removal.

Support:

- Existing transparent PNG images.
- AI background removal using rembg.
- Color-based background removal for simple backgrounds.
- Manual background color selection.
- Tolerance adjustment.

Requirements:

- Preserve character outlines.
- Avoid damaging thin weapons and accessories.
- Preserve semi-transparent pixels.
- Display before/after comparisons.
- Allow users to undo processing.
- Never overwrite source images.

Background removal must be optional because some artwork requires preserving background details.

---

## 10. Frame Normalization

This is one of the most important features.

All frames belonging to an animation must be normalized consistently.

Implement:

### Canvas Normalization

- User-defined canvas width and height.
- Consistent output dimensions.
- Transparent padding.
- Aspect ratio preservation.
- No unwanted stretching.

### Character Alignment

- Automatic bounding-box detection.
- Bounding-box center alignment.
- Configurable pivot point.
- Foot-contact alignment.
- Manual X/Y offsets.
- Per-frame adjustment.

### Pivot System

Support:

- Center.
- Bottom Center.
- Bottom Left.
- Bottom Right.
- Custom coordinates.

For platformer characters, Bottom Center should be the recommended default.

Do not automatically resize characters independently in a way that causes visible scale fluctuations.

Provide alignment guides and visual overlays.

---

## 11. Animation Preview Studio

Create a real-time animation preview system.

Features:

- Play.
- Pause.
- Stop.
- Previous frame.
- Next frame.
- FPS adjustment.
- Playback speed.
- Loop toggle.
- Background color selection.
- Transparent checkerboard background.
- Zoom.
- Grid overlay.
- Frame counter.

Display the animation exactly as the exported frames will appear.

Allow users to preview multiple animations independently.

Provide a timeline showing every frame.

---

## 12. Frame Editor

Create a visual frame management workspace.

Features:

- Frame thumbnails.
- Drag-and-drop reordering.
- Delete frame.
- Duplicate frame.
- Replace frame.
- Rotate frame.
- Flip horizontally.
- Flip vertically.
- Crop frame.
- Adjust frame offsets.
- Adjust pivot.
- Undo and redo.

Allow selecting multiple frames for batch operations.

Never destructively modify original source images.

---

## 13. Quality Control System

Implement automated validation.

Check for:

- Missing frames.
- Empty frames.
- Duplicate frames.
- Incorrect dimensions.
- Unexpected transparency.
- Character position inconsistencies.
- Large scale differences.
- Unusual bounding-box variations.
- Potential animation discontinuities.

Provide a quality report for every animation.

Use image comparison and computer vision where appropriate.

Important:

Automated quality checks should identify potential problems, not claim to guarantee animation quality.

Display warnings and allow manual approval.

---

## 14. Sprite Sheet Generator

Generate separate sprite sheets for every animation.

Features:

- Horizontal layout.
- Vertical layout.
- Grid layout.
- Maximum columns.
- Configurable spacing.
- Configurable margins.
- Transparent background.
- Power-of-two dimensions as an optional setting.
- PNG output.

Each sprite sheet must contain only the frames belonging to its animation.

Generate a metadata file containing:

- Character ID.
- Animation name.
- Frame count.
- FPS.
- Loop configuration.
- Frame dimensions.
- Frame order.
- Pivot coordinates.
- Sprite sheet layout.
- Frame rectangles.

---

## 15. Godot 4 Export

Create a dedicated Godot export module.

The export system must generate assets compatible with Godot 4.

Support two export methods.

### Method A: Individual PNG Frames

Export frames into separate animation directories.

Example:

characters/ahmose/
animations/
idle/
run/
jump/
attack/
death/

### Method B: Sprite Sheets

Export one sprite sheet per animation.

Example:

characters/ahmose/
spritesheets/
idle.png
run.png
jump.png
attack.png

### Godot Metadata

Generate a Godot-compatible import package or an Editor Script that creates:

- SpriteFrames resources.
- AnimatedSprite2D animation definitions.
- Animation FPS.
- Loop settings.
- Animation names.
- Frame ordering.

Do not generate fictional or invalid Godot resource formats.

Validate exported resources against actual Godot 4 compatibility.

The exported assets should be importable without requiring users to manually recreate every animation.

---

## 16. Processing Pipeline

Implement a reusable processing pipeline.

Each animation should follow these stages:

IMPORT
↓
FRAME DETECTION
↓
FRAME EXTRACTION
↓
BACKGROUND REMOVAL
↓
FRAME NORMALIZATION
↓
PIVOT ALIGNMENT
↓
QUALITY VALIDATION
↓
ANIMATION PREVIEW
↓
SPRITE SHEET GENERATION
↓
GODOT EXPORT

Every stage must be independently executable.

Users must be able to rerun an individual stage without restarting the entire pipeline.

Implement progress reporting and cancellation for long-running operations.

Use background execution so image processing never freezes the Flet interface.

---

## 17. Data and File Management

Use a clear separation between:

- Original source files.
- Intermediate processed files.
- Approved frames.
- Generated sprite sheets.
- Exported Godot resources.

Never overwrite original artwork.

Maintain processing logs and error reports.

Implement safe file operations and recovery from interrupted processing.

Use atomic writes for important project metadata.

---

## 18. Suggested Project Structure

animation-factory/
│
├── pyproject.toml
├── uv.lock
├── README.md
├── AGENTS.md
│
├── src/
│ └── animation_factory/
│ ├── main.py
│ │
│ ├── core/
│ │ ├── config.py
│ │ ├── models.py
│ │ ├── project_manager.py
│ │ └── events.py
│ │
│ ├── features/
│ │ ├── dashboard/
│ │ ├── projects/
│ │ ├── characters/
│ │ ├── animations/
│ │ ├── frame_import/
│ │ ├── frame_extraction/
│ │ ├── background_removal/
│ │ ├── normalization/
│ │ ├── preview/
│ │ ├── frame_editor/
│ │ ├── quality_control/
│ │ ├── sprite_sheets/
│ │ └── godot_export/
│ │
│ ├── processing/
│ │ ├── image_loader.py
│ │ ├── frame_detector.py
│ │ ├── image_processor.py
│ │ ├── alignment.py
│ │ ├── transparency.py
│ │ └── sprite_builder.py
│ │
│ ├── ui/
│ │ ├── app.py
│ │ ├── navigation.py
│ │ ├── theme.py
│ │ └── components/
│ │
│ └── utils/
│
├── tests/
│ ├── unit/
│ ├── integration/
│ └── fixtures/
│
└── examples/

---

## 19. Testing Requirements

Use pytest.

Test:

- Frame extraction.
- Grid detection.
- Background removal.
- Transparency preservation.
- Canvas normalization.
- Pivot alignment.
- Frame ordering.
- Sprite sheet generation.
- Metadata generation.
- Godot export.
- Project persistence.

Include test images with different sprite sheet layouts.

Do not mark a feature complete until its tests pass.

---

## 20. Development Rules

Follow these rules strictly:

1. Build a modular application.
2. Keep UI code separate from processing logic.
3. Use type hints.
4. Use clear function and class names.
5. Avoid unnecessary abstractions.
6. Avoid global mutable state.
7. Handle errors explicitly.
8. Never block the Flet UI during image processing.
9. Never destroy source artwork.
10. Keep the application usable without internet access.
11. Do not add an AI API integration unless explicitly requested.
12. Do not introduce cloud dependencies for local image processing.
13. Keep all processing reproducible.
14. Write tests for every critical processing module.

---

## 21. Implementation Strategy

Do not attempt to implement everything in one massive development step.

Break the project into independently testable milestones.

### Milestone 1 — Foundation

- Initialize project with uv.
- Set up Flet.
- Implement navigation.
- Implement project creation and persistence.
- Establish architecture.

### Milestone 2 — Image Import

- Import sprite sheets.
- Import individual frames.
- Implement frame detection.
- Implement frame extraction.
- Add preview.

### Milestone 3 — Processing

- Background removal.
- Frame normalization.
- Pivot alignment.
- Batch operations.

### Milestone 4 — Animation Studio

- Timeline.
- Frame editor.
- Real-time playback.
- FPS control.
- Animation configuration.

### Milestone 5 — Quality Control

- Frame validation.
- Alignment reports.
- Duplicate detection.
- Animation preview validation.

### Milestone 6 — Export

- Sprite sheet generation.
- JSON metadata.
- Godot 4 Editor Script.
- Export validation.

### Milestone 7 — Finalization

- Full integration testing.
- Performance optimization.
- Error handling.
- Documentation.
- Fedora Linux packaging.

---

## 22. Final Acceptance Criteria

The application is considered complete when:

1. A user can create an animation project.
2. Import an AI-generated sprite sheet.
3. Extract frames automatically.
4. Correct extraction manually.
5. Remove backgrounds.
6. Normalize dimensions and positioning.
7. Preview animations at configurable FPS.
8. Detect common frame problems.
9. Generate individual sprite sheets.
10. Export Godot-compatible animation resources.
11. Reopen the project without losing progress.
12. Process large images without freezing the interface.

The final result must be a reliable, polished desktop application suitable for repeated production of 2D game characters and animation assets.

Start by inspecting the project environment, then implement Milestone 1. Before implementing subsequent milestones, create a detailed task breakdown with dependencies and acceptance criteria. Do not skip tests or replace real functionality with placeholder implementations.
