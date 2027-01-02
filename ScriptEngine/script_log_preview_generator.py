# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import cv2
import numpy as np
import os
import datetime
import sys

try:
    from .script_log_tree_generator import ScriptLogTreeGenerator
except ImportError:
    from ScriptEngine.script_log_tree_generator import ScriptLogTreeGenerator

from ScriptEngine.common.constants.script_engine_constants import resolve_data_path
from ScriptEngine.common.logging.log_overlay import is_overlay_path, render_overlay_file

# The engine's own bin/, wherever it is started from: the controller starts it in
# the controller's folder. OpenCV's ffmpeg looks on the PATH for Cisco's H.264
# encoder (openh264-1.8.0-win64.dll, the one OpenCV 4.10 wants) and without it says
# "Failed to load OpenH264 library" and "Incorrect library version loaded". This
# repository doesn't carry that DLL: the controller downloads it when the user turns
# it on and puts its own folder on the PATH, and a developer can drop it in bin/.
bin_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'bin')
os.environ["PATH"] += os.pathsep + bin_path

class ScriptLogPreviewGenerator:
    def __init__(self):
        pass

    @staticmethod
    def log_tree_to_image_list(log_tree, image_list, last_image=None):
        # Check if this action should reuse the previous image
        if log_tree['name'].startswith('variableAssignment') or\
            log_tree['name'].startswith('sleepStatement') or\
            log_tree['name'].startswith('conditionalStatement') or\
            log_tree['name'].startswith('imageToTextAction') or\
            log_tree['name'].startswith('keyboardAction') or\
            log_tree['name'].startswith('userPromptAction'):
            if last_image is not None:
                # Reuse the previous image
                image_list.append({
                    'script_name': last_image['script_name'],
                    'action_name': log_tree['name'],
                    'post_file': last_image['post_file'],
                    'caption' : log_tree.get('summary', '') or '',
                    'start_time': log_tree.get('start_time', ''),
                    'device_slot': last_image.get('device_slot'),
                    'device_id': last_image.get('device_id')
                })
                # Update last_image to the newly added one (with new action_name)
                last_image = image_list[-1]
        elif log_tree['name'].startswith('detectObject') or\
            log_tree['name'].startswith('colorCompareAction') or\
            log_tree['name'].startswith('mouseInteractionAction') or\
            log_tree['name'].startswith('mouseMoveAction') or\
            log_tree['name'].startswith('sendMessageAction'):
            if "file_path" in log_tree['post_file']:
                image_list.append({
                    'script_name': log_tree['base_path'].split('/')[-2],
                    'action_name': log_tree['name'],
                    'post_file': log_tree['post_file']['file_path'],
                    'caption' : log_tree.get('summary', '') or '',
                    'start_time': log_tree.get('start_time', ''),
                    # Device slots: the slot the action ran on and the device bound there.
                    'device_slot': log_tree.get('device_slot'),
                    'device_id': log_tree.get('device_id')
                })
                # Update last_image to the newly added one
                last_image = image_list[-1]
        # Process children with the current last_image
        for child in log_tree.get('children', []):
            last_image = ScriptLogPreviewGenerator.log_tree_to_image_list(child, image_list, last_image)
        return last_image

    @staticmethod
    def read_frame(post_file):
        """The image for a post_file path: a PNG, or an overlay rendered onto its screenshot."""
        frame_path = resolve_data_path(post_file)
        if is_overlay_path(frame_path):
            try:
                return render_overlay_file(frame_path)
            except (OSError, ValueError) as error:
                print(f"Error rendering overlay {frame_path}: {error}", file=sys.stderr)
                return None
        return cv2.imread(frame_path)

    @staticmethod
    def wrap_text(text, max_chars):
        """Wrap text to fit within max_chars characters per line. Respects existing newlines."""
        if not text:
            return []
        
        all_lines = []
        # First split by newlines to respect existing line breaks
        paragraphs = text.split('\n')
        
        for paragraph in paragraphs:
            words = paragraph.split(' ')
            current_line = []
            current_length = 0
            
            for word in words:
                # Add 1 for space if not first word
                word_length = len(word) + (1 if current_line else 0)
                
                if current_length + word_length <= max_chars or len(current_line) == 0:
                    # Word fits or it's the first word (must add it even if too long)
                    current_line.append(word)
                    current_length += word_length
                else:
                    # Current line is full, start a new line
                    all_lines.append(' '.join(current_line))
                    current_line = [word]
                    current_length = len(word)
            
            # Add the last line of the paragraph
            if current_line:
                all_lines.append(' '.join(current_line))
        
        return all_lines

    @staticmethod
    def overlay_text(image, text, position, font=cv2.FONT_HERSHEY_SIMPLEX, font_scale=1, color=(255, 255, 255),
                     thickness=2, max_chars=None, outline=True):
        """Overlay text onto the image at the given position. If max_chars is provided, wrap text to fit.
        Also handles newlines in the text. If outline is True, draws black outline around white text."""
        if max_chars is not None:
            # Wrap text and display multiple lines
            lines = ScriptLogPreviewGenerator.wrap_text(text, max_chars)
        elif '\n' in text:
            # Text contains newlines, split and display each line
            lines = text.split('\n')
        else:
            # Single line text
            if outline:
                # Draw black outline first with larger thickness
                outline_color = (0, 0, 0)
                outline_thickness = thickness + 3
                cv2.putText(image, text, position, font, font_scale, outline_color, outline_thickness)
            cv2.putText(image, text, position, font, font_scale, color, thickness)
            return
        
        # Display multiple lines
        (_, line_height), _ = cv2.getTextSize('M', font, font_scale, thickness)
        line_spacing = int(line_height * 1.2)  # 20% spacing between lines
        
        for i, line in enumerate(lines):
            y = position[1] + (i * line_spacing)
            if outline:
                # Draw black outline first with larger thickness
                outline_color = (0, 0, 0)
                outline_thickness = thickness + 3
                cv2.putText(image, line, (position[0], y), font, font_scale, outline_color, outline_thickness)
            cv2.putText(image, line, (position[0], y), font, font_scale, color, thickness)

    @staticmethod
    def even_size(width, height):
        """The size rounded up to even numbers, which H.264's usual 4:2:0 colour needs.

        With an odd size some encoders drop the last row or column, and others
        write a file that not every player can decode.
        """
        return width + width % 2, height + height % 2

    @staticmethod
    def resize_with_padding(image, target_width, target_height):
        """
        Resize an image while keeping the aspect ratio intact. Add padding if necessary to match the target dimensions.
        """
        height, width = image.shape[:2]

        if target_width == width and target_height == height:
            return image

        missing_width, missing_height = target_width - width, target_height - height
        if missing_width in (0, 1) and missing_height in (0, 1):
            # One pixel short of the target (see even_size): repeat the last row or
            # column. Rescaling for it would blur the whole picture.
            return cv2.copyMakeBorder(image, 0, missing_height, 0, missing_width, cv2.BORDER_REPLICATE)

        aspect_ratio_image = width / height
        aspect_ratio_target = target_width / target_height

        if aspect_ratio_image > aspect_ratio_target:
            # Image is wider than the target: resize based on width
            new_width = target_width
            new_height = int(target_width / aspect_ratio_image)
        else:
            # Image is taller than the target: resize based on height
            new_height = target_height
            new_width = int(target_height * aspect_ratio_image)

        # Resize the image to the new dimensions
        resized_image = cv2.resize(image, (new_width, new_height))

        # Create a black canvas for the target size
        canvas = np.zeros((target_height, target_width, 3), dtype=np.uint8)

        canvas[0:new_height, 0:new_width] = resized_image

        return canvas

    @staticmethod
    def parse_start_time(start_time_str):
        """Parse start_time string to datetime object."""
        try:
            # Format: "%Y-%m-%d %H:%M:%S.%f"
            return datetime.datetime.strptime(start_time_str, "%Y-%m-%d %H:%M:%S.%f")
        except (ValueError, TypeError):
            return None

    @staticmethod
    def images_to_video(image_paths, output_path, fps=30, realtime=False):
        if not image_paths:
            raise ValueError("image_paths is empty; cannot create video")
        # Iterate until we find an action that has an actual image (readable and valid shape)
        first_image = None
        for entry in image_paths:
            img = ScriptLogPreviewGenerator.read_frame(entry['post_file'])
            if img is not None and hasattr(img, 'shape') and len(img.shape) >= 2 and img.shape[0] > 0 and img.shape[1] > 0:
                first_image = img
                break
        if first_image is None:
            raise RuntimeError(
                "Could not read any valid image from image_paths. Check that post_file paths exist and are valid images."
            )
        width, height = ScriptLogPreviewGenerator.even_size(first_image.shape[1], first_image.shape[0])

        # avc1 is the MP4-friendly H.264 tag; 'H264' triggers fallback warnings on some builds
        fourcc = cv2.VideoWriter_fourcc(*'avc1')
        video = cv2.VideoWriter(output_path, fourcc, fps, (width, height))
        if not video.isOpened():
            raise RuntimeError(f"Failed to open VideoWriter for {output_path}")

        if realtime:
            # Real-time mode: calculate frame durations based on start_time.
            # We model the actions as a real-time timeline and sample it at the
            # fixed frame interval (1/fps). For each frame sample point k/fps we
            # render whichever action's window [elapsed, elapsed + duration)
            # contains that point. Because sampling starts at k=0 (the very start
            # of an action's window), when a burst of actions each completes in
            # less than 1/fps the FIRST action of the burst is the one rendered,
            # and it is held until 1/fps has passed (the next sample point), at
            # which point whichever action is then active is rendered. This keeps
            # the video in sync with real time instead of playing slower.
            elapsed = 0.0          # cumulative real time at the start of this action
            frames_written = 0     # also the index of the next frame sample point
            for i, image_path in enumerate(image_paths):
                img = ScriptLogPreviewGenerator.read_frame(image_path['post_file'])

                if img is None:
                    print(f"Error reading {image_path}. Skipping.", file=sys.stderr)
                    continue
                img = ScriptLogPreviewGenerator.resize_with_padding(img, width, height)
                
                ScriptLogPreviewGenerator.overlay_text(img, ScriptLogPreviewGenerator.frame_title(image_path), (50, 50))
                ScriptLogPreviewGenerator.overlay_text(img, image_path['action_name'], (50, 100))
                # Wrap caption text at 80 characters per line
                caption_text = image_path.get('caption', '') or ''
                ScriptLogPreviewGenerator.overlay_text(img, caption_text, (50, 150), max_chars=70)
                
                # Calculate duration for this frame
                current_start_time = ScriptLogPreviewGenerator.parse_start_time(image_path.get('start_time', ''))
                
                if i < len(image_paths) - 1:
                    # Calculate time until next action starts
                    next_start_time = ScriptLogPreviewGenerator.parse_start_time(image_paths[i + 1].get('start_time', ''))
                    if current_start_time and next_start_time:
                        duration_seconds = (next_start_time - current_start_time).total_seconds()
                    else:
                        # Fallback: use default duration if parsing fails
                        duration_seconds = 1.0
                else:
                    # Last frame: display for a default duration
                    duration_seconds = 2.0
                
                # Advance the timeline and write one frame for every sample point
                # k/fps that falls inside this action's window. Sub-1/fps actions
                # whose window contains no sample point are dropped; their time is
                # still accounted for via `elapsed`, so the buffering is quantized
                # by 1/fps and the frame count never outpaces real time.
                action_end = elapsed + duration_seconds
                while frames_written < action_end * fps:
                    video.write(img)
                    frames_written += 1
                elapsed = action_end
        else:
            # Regular mode: each image appears once
            for image_path in image_paths:
                img = ScriptLogPreviewGenerator.read_frame(image_path['post_file'])

                if img is None:
                    print(f"Error reading {image_path}. Skipping.", file=sys.stderr)
                    continue
                img = ScriptLogPreviewGenerator.resize_with_padding(img, width, height)
                
                ScriptLogPreviewGenerator.overlay_text(img, ScriptLogPreviewGenerator.frame_title(image_path), (50, 50))
                ScriptLogPreviewGenerator.overlay_text(img, image_path['action_name'], (50, 100))
                # Wrap caption text at 80 characters per line
                caption_text = image_path.get('caption', '') or ''
                ScriptLogPreviewGenerator.overlay_text(img, caption_text, (50, 150), max_chars=70)
                
                video.write(img)

        # Release everything when job is finished
        video.release()

    @staticmethod
    def frame_title(image_path):
        """The frame's first line: the script, and the slot it ran on (device slots)."""
        slot = image_path.get('device_slot')
        return '{} [{}]'.format(image_path['script_name'], slot) if slot else image_path['script_name']

    @staticmethod
    def split_by_device(image_list, output_path):
        """[(output path, frames)]: one video per device the run used (device slots).

        The device with the most frames keeps output_path, the file the
        controller and the studio know; each other device gets
        `{name}-{slot}{ext}`, its slot the one most of its frames ran on. A run
        on one device (or from before slots) gives one video, as before.
        """
        groups = {}
        for frame in image_list:
            groups.setdefault(frame.get('device_id') or '', []).append(frame)
        if len(groups) <= 1:
            return [(output_path, image_list)]
        ordered = sorted(groups.values(), key=len, reverse=True)
        base, ext = os.path.splitext(output_path)
        out = [(output_path, ordered[0])]
        taken = {output_path}
        for frames in ordered[1:]:
            slots = [f.get('device_slot') for f in frames if f.get('device_slot')]
            slot = max(set(slots), key=slots.count) if slots else 'device'
            path = '{}-{}{}'.format(base, slot, ext)
            n = 2
            while path in taken:
                path = '{}-{}-{}{}'.format(base, slot, n, ext)
                n += 1
            taken.add(path)
            out.append((path, frames))
        return out

    @staticmethod
    def assemble_script_log_preview(action_log_path, output_path, realtime=False):
        log_tree = {
            'action_log_path': action_log_path
        }
        ScriptLogTreeGenerator.assemble_script_log_tree(log_tree)
        image_list = []
        ScriptLogPreviewGenerator.log_tree_to_image_list(log_tree, image_list)
        for path, frames in ScriptLogPreviewGenerator.split_by_device(image_list, output_path):
            if len(frames) == 0:
                continue
            if realtime:
                # For real-time mode, use higher FPS for smoother playback
                ScriptLogPreviewGenerator.images_to_video(frames, path, fps=30, realtime=True)
            else:
                ScriptLogPreviewGenerator.images_to_video(frames, path, fps=2)

def main():
    import argparse
    parser = argparse.ArgumentParser(description='Script Log Preview Generator')
    parser.add_argument('action_log_path', help='Path to action log file')
    parser.add_argument('output_file_name', help='Output file name')
    parser.add_argument('--realtime', action='store_true', default=True, help='Generate a real-time video based on start_time instead of a fixed-rate video')
    args = parser.parse_args()
    
    # print('Running ScriptLogPreviewGenerator with args', args.action_log_path, args.output_file_name, '--realtime' if args.realtime else '')
    ScriptLogPreviewGenerator.assemble_script_log_preview(
        args.action_log_path,
        args.output_file_name,
        realtime=args.realtime
    )

if __name__ == '__main__':
    main()
