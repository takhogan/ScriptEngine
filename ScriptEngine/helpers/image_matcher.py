# ScriptEngine - Backend engine for ScreenPlan Scripts
# Copyright (C) 2024  ScriptEngine Contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program; if not, write to the Free Software Foundation, Inc.,
# 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA.

import os

import cv2
import numpy as np
import random
from ScriptEngine.common.script_engine_utils import dist
from ScriptEngine.common.types import ScreenPlanImage, TemplateMatch
from ScriptEngine.helpers.detect_scene_helper import crop_to_mask_location
from ScriptEngine.helpers import scale_memory, scale_search
from ScriptEngine.helpers.scale_memory import ScaleMemory

MINIMUM_MATCH_PIXEL_SPACING = 15
# Where --high-compatibility is kept (docs/multiscale-template-matching.md).
SCALE_MATCH_ENV = 'SCREENPLAN_SCALE_MATCH'
from ScriptEngine.common.logging.script_logger import ScriptLogger
from ScriptEngine.common.logging.log_overlay import Overlay, bgr_to_hex, int_point

script_logger = ScriptLogger()


class ImageMatchError(Exception):
    """A template match that cannot be run (a template that will not convert,
    a match with no results). Raised instead of exiting the process, so a
    detect called as a library, or the engine, can report it."""


class DetectorUnavailableError(ImageMatchError):
    """A detectObject names a detector the engine does not implement."""


class ImageMatcher:
    def __init__(self):
        pass

    @staticmethod
    def template_match(detectObject,
                       screencap_im_bgr, floating_detect_obj,
                       detector_name, script_mode, match_point,
                       check_image_scale=True,
                       output_cropping=None,
                       threshold=0.96, use_color=True, use_mask=True) -> tuple[list[ScreenPlanImage], np.ndarray]:
        scale = (1.0, 1.0)
        if detector_name == "pixelDifference":
            matches, match_result, scale = ImageMatcher.produce_scaled_template_matches(
                detectObject,
                screencap_im_bgr,
                floating_detect_obj,
                check_image_scale=check_image_scale,
                output_cropping=output_cropping,
                threshold=threshold,
                use_color=use_color,
                use_mask=use_mask
            )
        elif detector_name == "scaledPixelDifference":
            pass
        elif detector_name == "logisticClassifier":
            script_logger.log("logistic detector unimplemented ", level='error')
            raise DetectorUnavailableError('detector logisticClassifier is not implemented')
        else:
            script_logger.log("detector unimplemented! ", level='error')
            raise DetectorUnavailableError('detector {} is not implemented'.format(detector_name))

        output_mask = floating_detect_obj["outputMask_single_channel"]
        if tuple(scale) != (1.0, 1.0):
            # A match at another scale is as if the template had been cut on
            # this screen: its mask (the click area) at the matched size.
            output_mask = scale_search.scale_template(output_mask, scale, cv2.INTER_NEAREST)
        h, w = output_mask.shape[0:2]

        n_matches = len(matches)
        return [
            ScreenPlanImage(
                input_type='shape',
                point=(
                    (m.point[0] + match_point[0], m.point[1] + match_point[1])
                    if match_point is not None
                    else m.point
                ),
                output_mask=output_mask,
                matched_area=m.matched_area,
                height=h,
                width=w,
                original_image=detectObject['input_obj']['original_image'],
                original_image_blurred=detectObject['input_obj'].get('original_image_blurred'),
                original_height=detectObject['input_obj']['original_height'],
                original_width=detectObject['input_obj']['original_width'],
                score=m.score,
                n_matches=n_matches,
                detect_object_result=True,
            )
            for m in matches
        ], match_result, scale


    @staticmethod
    def template_match_mask(template, mask):
        """The mask to give cv2.matchTemplate for this template, or None to match without one.

        A mask that keeps every pixel (uniform and non-zero, the same size as the
        template) gives the same TM_CCOEFF_NORMED scores as no mask, and OpenCV's
        masked match does several times the work, so it is dropped. It is kept when
        the template is flat (zero variance, one value per channel): there the
        masked match scores inf/NaN, which never pass the threshold, while the
        unmasked one scores 1.0 everywhere for a grey template.
        """
        if mask is None or mask.size == 0 or template is None or template.size == 0:
            return mask
        if mask.shape[:2] != template.shape[:2]:
            return mask
        mask_min, mask_max = mask.min(), mask.max()
        if mask_min != mask_max or mask_max == 0:
            return mask
        channels = template.reshape(-1, template.shape[2] if template.ndim == 3 else 1)
        if (channels.min(axis=0) == channels.max(axis=0)).all():
            return mask
        return None

    @staticmethod
    def produce_template_matches(
            detectObject,
            screencap_im_bgr,
            floating_detect_obj,
            check_image_scale,
            output_cropping=None,
            threshold=0.96, use_color=True, use_mask=True, script_mode='test') -> tuple[list[TemplateMatch], np.ndarray]:
        matches, match_result, _ = ImageMatcher.produce_scaled_template_matches(
            detectObject, screencap_im_bgr, floating_detect_obj, check_image_scale,
            output_cropping=output_cropping, threshold=threshold, use_color=use_color,
            use_mask=use_mask, script_mode=script_mode
        )
        return matches, match_result

    @staticmethod
    def scale_match_mode():
        """'learned' (high compatibility, the default) or 'legacy'
        (--no-high-compatibility, or SCREENPLAN_SCALE_MATCH=legacy): the old
        stored-size match, then the capture stretched to the source size."""
        return 'legacy' if os.environ.get(SCALE_MATCH_ENV, '').strip().lower() == 'legacy' else 'learned'

    @staticmethod
    def set_high_compatibility(enabled):
        """The engine's --high-compatibility option. It is kept in the
        environment, where the detect pool's worker processes (spawned, so
        they share no module state) read it too. None leaves it as it is."""
        if enabled is None:
            return
        os.environ[SCALE_MATCH_ENV] = 'learned' if enabled else 'legacy'

    @staticmethod
    def capture_size(detectObject, screencap_im_bgr, check_image_scale):
        """(width, height) of the screenshot the detect searches: the input's own
        size, or for an input that is an earlier match, the screenshot it came from."""
        if not check_image_scale:
            input_obj = detectObject.get('input_obj') or {}
            width, height = input_obj.get('original_width') or 0, input_obj.get('original_height') or 0
            if width and height:
                return int(width), int(height)
        return int(screencap_im_bgr.shape[1]), int(screencap_im_bgr.shape[0])

    @staticmethod
    def produce_scaled_template_matches(
            detectObject,
            screencap_im_bgr,
            floating_detect_obj,
            check_image_scale,
            output_cropping=None,
            threshold=0.96, use_color=True, use_mask=True, script_mode='test'):
        """The template's matches, the match result they came from, and the
        (sx, sy) the template was resized by (docs/multiscale-template-matching.md).

        A capture the size of the template's source screen, the
        useImageRescaledToScreenOnly option and SCREENPLAN_SCALE_MATCH=legacy
        match as before (produce_legacy_template_matches)."""
        action_data = detectObject["actionData"]
        use_resized_im_only = action_data.get("useImageRescaledToScreenOnly") == "true" or action_data.get("useImageRescaledToScreenOnly") is True
        source_size = (floating_detect_obj.get("sourceScreenWidth"), floating_detect_obj.get("sourceScreenHeight"))
        try:
            source_size = (int(source_size[0]), int(source_size[1]))
        except (TypeError, ValueError):
            source_size = None
        capture_size = ImageMatcher.capture_size(detectObject, screencap_im_bgr, check_image_scale)
        sizes_differ = source_size is not None and min(source_size) > 0 and source_size != capture_size
        if use_resized_im_only or not sizes_differ or ImageMatcher.scale_match_mode() == 'legacy':
            mode = 'legacy' if sizes_differ else 'same-size'
            script_logger.get_action_log().update_result({'template': {'scale_mode': mode, 'scale': [1.0, 1.0]}})
            matches, match_result = ImageMatcher.produce_legacy_template_matches(
                detectObject, screencap_im_bgr, floating_detect_obj, check_image_scale,
                output_cropping=output_cropping, threshold=threshold, use_color=use_color,
                use_mask=use_mask, script_mode=script_mode
            )
            return matches, match_result, (1.0, 1.0)
        return ImageMatcher.produce_multiscale_template_matches(
            detectObject, screencap_im_bgr, floating_detect_obj, source_size, capture_size,
            output_cropping=output_cropping, threshold=threshold, use_color=use_color,
            use_mask=use_mask, script_mode=script_mode
        )

    @staticmethod
    def produce_multiscale_template_matches(
            detectObject, screencap_im_bgr, floating_detect_obj, source_size, capture_size,
            output_cropping=None, threshold=0.96, use_color=True, use_mask=True, script_mode='test'):
        """A capture whose size differs from the template's source screen: the
        scales learned for this device and pair, or a search while there are none."""
        template_bgr = floating_detect_obj["img"]
        mask_gray = floating_detect_obj["mask_single_channel"]
        try:
            search_template = template_bgr if use_color else cv2.cvtColor(template_bgr, cv2.COLOR_BGR2GRAY)
            match_mask = ImageMatcher.template_match_mask(search_template, mask_gray) if use_mask else None
        except cv2.error:
            script_logger.log('error converting the template for matching', level='error')
            raise ImageMatchError('could not convert the template for matching')
        matcher = scale_search.ScaleMatcher(screencap_im_bgr, template_bgr, match_mask, use_color)
        rx = capture_size[0] / source_size[0]
        ry = capture_size[1] / source_size[1]
        key = scale_memory.pair_key(source_size, capture_size)
        # Learning is per device: a detect with no device (a scorer, a library
        # call) searches every time.
        device = detectObject.get('scale_device')
        learning = detectObject.get('scale_learning', True) and device is not None
        memory = ScaleMemory.for_device(device) if learning else None
        learned = memory.learned(key) if memory is not None else []
        learn_score = max(threshold, scale_memory.LEARN_MIN_SCORE)
        meets = lambda score: score >= threshold

        tried = []

        def try_scale(scale):
            entry, made = matcher.best_near(scale, threshold)
            tried.extend(made)
            return entry

        chosen = None
        searched = False
        if learned:
            mode = 'learned'
            for scale in learned:
                entry = try_scale(scale)
                if meets(entry.score):
                    chosen = entry
                    memory.note_hit(key)
                    if entry.score >= learn_score:
                        # Counted for the learned scale, not its whole-pixel neighbour.
                        memory.record('learned_hit', key, scale[0], scale[1], urgent=False)
                    break
            if chosen is None and memory.note_miss(key):
                mode = 'exploring'
                searched = True
                # The likely scales only: a device that changed changed to one of those.
                found = scale_search.search(matcher, rx, ry, threshold, seeds=tried, grid=False)
                tried = found.tried
                if found.scale is not None and meets(found.score):
                    chosen = scale_search.Tried(found.scale, found.score, found.match_result)
                    if found.score >= learn_score and not found.ambiguous:
                        if scale_memory.in_set(found.learn_scale, learned):
                            # A learned scale after all (its neighbourhood, past the pixel neighbours).
                            memory.record('learned_hit', key, found.learn_scale[0], found.learn_scale[1])
                        else:
                            memory.record('outside_found', key, found.learn_scale[0], found.learn_scale[1])
        else:
            mode = 'searching'
            learn_as = None   # the scale a confident hit teaches
            result = matcher.match((1.0, 1.0))
            entry = scale_search.Tried((1.0, 1.0), scale_search.best_score(result), result)
            tried.append(entry)
            if meets(entry.score):
                chosen, learn_as = entry, (1.0, 1.0)
            else:
                # The scales observed so far, then the stretch to the capture
                # (what the old matching tried), before any search.
                cheap = memory.observed(key) if memory is not None else []
                if not any(scale_memory.same_scale(s, (rx, ry)) for s in cheap):
                    cheap.append((rx, ry))
                for scale in cheap:
                    if scale_memory.same_scale(scale, (1.0, 1.0)):
                        continue
                    entry = try_scale(scale)
                    if meets(entry.score):
                        chosen, learn_as = entry, scale
                        break
            if chosen is None and (memory is None or memory.note_search_miss(key)):
                searched = True
                found = scale_search.search(matcher, rx, ry, threshold, seeds=tried)
                tried = found.tried
                if found.scale is not None and meets(found.score):
                    chosen = scale_search.Tried(found.scale, found.score, found.match_result)
                    learn_as = None if found.ambiguous else found.learn_scale
            if chosen is not None and memory is not None:
                memory.note_hit(key)
                if learn_as is not None and chosen.score >= learn_score:
                    memory.record('observe', key, learn_as[0], learn_as[1])

        full_tried = [t for t in tried if t.match_result is not None]
        if chosen is None:
            # A miss: the best score anywhere, for the overlay and the scorer.
            chosen = max(full_tried, key=lambda t: t.score) if full_tried else scale_search.Tried((1.0, 1.0), -1.0, None)
        scale = tuple(round(v, 4) for v in chosen.scale)
        script_logger.log('Template matched in mode {} at scale {} (score {:.3f}) after {} full-size matches, pair {}'.format(
            mode, scale, chosen.score, len(full_tried), key), level='debug')
        script_logger.get_action_log().update_result({'template': {
            'use_color': bool(use_color),
            'use_mask': bool(use_mask),
            'resized': False,
            'scale_mode': mode,
            'scale': [scale[0], scale[1]],
            'scales_tried': len(full_tried),
            'searched': searched,
        }})
        match_result = chosen.match_result
        if match_result is None:
            match_result = np.full((1, 1), -1.0, dtype=np.float32)
        thresholded = np.where(~np.isnan(match_result) & (np.inf > match_result) & (match_result >= threshold))
        scaled_template = scale_search.scale_template(template_bgr, chosen.scale)
        scaled_output_mask = scale_search.scale_template(floating_detect_obj["outputMask"], chosen.scale, cv2.INTER_NEAREST)
        matches, match_result = ImageMatcher.filter_matches(
            detectObject,
            match_result,
            thresholded,
            screencap_im_bgr,
            scaled_template,
            scaled_output_mask,
            script_mode=script_mode,
            output_cropping=scale_search.scale_mask_location(output_cropping, chosen.scale) if output_cropping is not None else None,
            scale=chosen.scale
        )
        return matches, match_result, chosen.scale

    @staticmethod
    def produce_legacy_template_matches(
            detectObject,
            screencap_im_bgr,
            floating_detect_obj,
            check_image_scale,
            output_cropping=None,
            threshold=0.96, use_color=True, use_mask=True, script_mode='test') -> tuple[list[TemplateMatch], np.ndarray]:
        # https://docs.opencv.org/3.4/de/da9/tutorial_template_matching.html
        screencap_search_bgr = floating_detect_obj["img"]
        screencap_mask_gray = floating_detect_obj["mask_single_channel"]
        screencap_outputmask_bgr = floating_detect_obj["outputMask"]
        source_screen_height = floating_detect_obj["sourceScreenHeight"]
        source_screen_width = floating_detect_obj["sourceScreenWidth"]

        capture_height = screencap_im_bgr.shape[0]
        capture_width = screencap_im_bgr.shape[1]
        is_dims_mismatch = check_image_scale and (capture_width != source_screen_width or capture_height != source_screen_height)
        height_translation = 1
        width_translation = 1
        match_result = None
        thresholded_match_results = None
        is_match_error = False
        threshold_match_results = lambda match_results: np.where(
            ~np.isnan(match_results) & (np.inf > match_results) & (match_results >= threshold)
        )
        use_resized_im_only = detectObject["actionData"]["useImageRescaledToScreenOnly"] == "true" or detectObject["actionData"]["useImageRescaledToScreenOnly"]

        pre_log = 'Performing template match with options use_color {}, use_mask {}\n'.format(
            str(use_color), str(use_mask)
        ) + ' on image of size {}, search image of size {} and mask of size {}'.format(
            str(screencap_im_bgr.shape),
            str(screencap_search_bgr.shape),
            str(screencap_mask_gray.shape)
        )
        script_logger.log(pre_log, level='debug')
        # The template and mask are the same for the full-size and the resized match.
        try:
            search_template = cv2.cvtColor(screencap_search_bgr.copy(), cv2.COLOR_BGR2GRAY) if not use_color else screencap_search_bgr
            match_mask = ImageMatcher.template_match_mask(search_template, screencap_mask_gray) if use_mask else None
        except cv2.error:
            # A template cvtColor rejects: matchTemplate(None) below raises cv2.error,
            # handled there as before.
            search_template = None
            match_mask = None
        if use_mask and match_mask is None:
            script_logger.log('Mask keeps every pixel of the template: matching without it', level='debug')
        resized_search = False
        resized_im_log = ''
        if not use_resized_im_only:
            try:
                script_logger.log('Starting match template', level='debug')
                match_result = cv2.matchTemplate(
                    cv2.cvtColor(screencap_im_bgr.copy(), cv2.COLOR_BGR2GRAY) if not use_color else screencap_im_bgr,
                    search_template,
                    cv2.TM_CCOEFF_NORMED,result=None,
                    mask=match_mask
                )
                script_logger.log('Finished match template', level='debug')
            except cv2.error as e:
                is_match_error = True

            if match_result is not None:
                thresholded_match_results = threshold_match_results(match_result)
        else:
            resized_im_log = 'Skipping unresized template match as use resized image only is selected'
            script_logger.log(resized_im_log)
            pre_log += '\n' + resized_im_log
        if ((
            is_match_error
            or (thresholded_match_results is not None
            and len(thresholded_match_results[0]) == 0)
        ) and is_dims_mismatch) or use_resized_im_only:
            parse_resized_img = True
            try:
                screencap_im_bgr_resized = cv2.resize(
                    screencap_im_bgr.copy(),
                    (source_screen_width, source_screen_height),
                    interpolation=cv2.INTER_AREA
                )
                mid_log = ('Unresized template match failed. ' if resized_im_log == '' else '') + \
                          'Performing resized template match' +\
                          ' on image of size {}, search image of size {} and mask of size {}.\n'.format(
                    str(screencap_im_bgr.shape),
                    str(screencap_search_bgr.shape),
                    str(screencap_mask_gray.shape)
                )
                mid_log += f'Resized image to fit original dimensions width {source_screen_width} and height {source_screen_height}'
                script_logger.log(mid_log, level='debug')
                script_logger.log('Starting match template', level='debug')
                match_result_resized = cv2.matchTemplate(
                    cv2.cvtColor(screencap_im_bgr_resized.copy(), cv2.COLOR_BGR2GRAY) if not use_color else screencap_im_bgr_resized,
                    search_template,
                    cv2.TM_CCOEFF_NORMED, result=None,
                    mask=match_mask
                )
                script_logger.log('Finished match template', level='debug')

                # script_logger.log('match_result_resize ', threshold_match_results(match_result_resized))
                # exit(0)
            except cv2.error as e:
                if is_match_error:
                    script_logger.log('error in resized match template : ', e, level='error')
                    raise ImageMatchError('template match on the resized capture failed: {}'.format(e)) from e
                else:
                    parse_resized_img = False
            if parse_resized_img:
                resized_search = True
                screencap_im_bgr = screencap_im_bgr_resized
                match_result = match_result_resized
                thresholded_match_results = threshold_match_results(match_result)
                height_translation = capture_height/source_screen_height
                width_translation = capture_width/source_screen_width
        # if there is an erorr resize image to original dims, pass translation factor to filter_matches
        script_logger.get_action_log().update_result({'template': {
            'use_color': bool(use_color),
            'use_mask': bool(use_mask),
            'resized': resized_search,
        }})

        return ImageMatcher.filter_matches(
            detectObject,
            match_result,
            thresholded_match_results,
            screencap_im_bgr,
            screencap_search_bgr,
            screencap_outputmask_bgr,
            height_translation=height_translation,
            width_translation=width_translation,
            script_mode=script_mode,
            output_cropping=output_cropping
        )

    @staticmethod
    def filter_matches(
            detectObject,
            match_result,
            thresholded_match_results,
            screencap_im_bgr,
            screencap_search_bgr,
            screencap_outputmask_bgr,
            height_translation=1,
            width_translation=1,
            script_mode='test', output_cropping=None, scale=(1.0, 1.0)) -> tuple[list[TemplateMatch], np.ndarray]:

        h, w = screencap_search_bgr.shape[0:2]
        dist_threshold = max(min(h, w) * 0.2, MINIMUM_MATCH_PIXEL_SPACING)
        matches: list[TemplateMatch] = []
        match_img_index = 1
        if thresholded_match_results is None:
            script_logger.log('image matching failed as thresholded_match_results is None, check inputExpression of action', level='error')
            raise ImageMatchError('image matching failed: no match results, check the action\'s inputExpression')
        unpacked_results = list(zip(*thresholded_match_results[::-1]))
        initial_matches = len(unpacked_results)
        for pt in unpacked_results:
            redundant = False
            match_score = match_result[pt[1], pt[0]]
            match_img_bgr = cv2.bitwise_and(screencap_im_bgr[pt[1]:pt[1] + h, pt[0]:pt[0] + w].copy(),
                                            screencap_outputmask_bgr)
            if output_cropping is not None:
                match_img_bgr = crop_to_mask_location(match_img_bgr, output_cropping).copy()
            if match_score == np.inf:
                continue
            adjusted_pt_x = pt[0] * width_translation
            adjusted_pt_y = pt[1] * height_translation
            # script_logger.log('filtered matches : ', len(matches), pt)
            for match_index in range(0, len(matches)):
                match = matches[match_index]
                match_coord = match.point
                match_dist = dist(
                    match_coord[0],
                    match_coord[1],
                    adjusted_pt_x,
                    adjusted_pt_y
                )
                # script_logger.log('dist_comparison : ', match_coord, pt, match_dist, dist_threshold)
                # script_logger.log('dist ', match_dist)
                if match_dist < dist_threshold:
                    if match_score > match.score:
                        matches[match_index] = TemplateMatch(
                            point=(adjusted_pt_x, adjusted_pt_y),
                            score=match_score,
                            matched_area=match_img_bgr,
                            scale=tuple(scale)
                        )
                    redundant = True
                    break
            if redundant:
                continue
            else:
                matches.append(
                    TemplateMatch(
                        point=(adjusted_pt_x, adjusted_pt_y),
                        score=match_score,
                        matched_area=match_img_bgr,
                        scale=tuple(scale)
                    )
                )
                match_img_index += 1
        matches.sort(reverse=True, key=lambda match: match.score)
        initial_result_log = '{} initial matches meeting threshold. {} matches after pruning.\n'.format(
            initial_matches,
            len(matches)
        )

        script_logger.log(initial_result_log)
        script_logger.get_action_log().update_result({'template': {
            'initial_match_count': initial_matches,
            'match_count': len(matches),
        }})
        return matches, match_result

    @staticmethod
    def best_candidate(match_result):
        """The best scoring position of a template match, met the threshold or
        not: `((x, y), score)` in the match result's own pixels, or None when it
        has no finite score (a mask can make every position NaN or inf)."""
        if match_result is None or match_result.size == 0:
            return None
        valid_matched_points = np.where(np.isinf(match_result) | np.isnan(match_result), -np.inf, match_result)
        if np.max(valid_matched_points) == -np.inf:
            return None
        best_point_yx = np.unravel_index(np.argmax(valid_matched_points), valid_matched_points.shape)
        return (int(best_point_yx[1]), int(best_point_yx[0])), float(match_result[best_point_yx])

    @staticmethod
    def adjust_box_to_bounds(pt, box_width, box_height, screen_width, screen_height, box_thickness):
        x_overshoot = pt[0] + box_width + box_thickness - screen_width
        y_overshoot = pt[1] + box_height + box_thickness - screen_height
        return (
            max(0, box_width - x_overshoot if x_overshoot > 0 else box_width),
            max(0, box_height - y_overshoot if y_overshoot > 0 else box_height)
        )

    @staticmethod
    def create_result_overlay(detectObject, screencap_im_bgr, input_expression_match_point_xy_absolute, screencap_search_bgr, matches, match_result):
        """The detectObject post image (matches over the input) as a log overlay.

        Layers are drawn in the input's own coordinates. When the input came
        from an input expression (fixed_scale), they are drawn in a frame placed
        at the input's match point inside the blurred full screenshot, so the
        match is shown in context. The pre image is always the input itself: the
        screenshot, or, when the input is an earlier action's output (a match,
        a transformed match), that output. The overlay's result holds the
        matches and the best position, in screenshot coordinates.
        """
        input_x = int(input_expression_match_point_xy_absolute[0])
        input_y = int(input_expression_match_point_xy_absolute[1])
        input_h, input_w = screencap_im_bgr.shape[:2]
        h, w = screencap_search_bgr.shape[0:2]
        threshold = float(detectObject['actionData']['threshold'])
        detect_action_type = detectObject['actionData']['detectActionType']
        input_obj = detectObject['input_obj']
        fixed_scale = input_obj['fixed_scale']

        if fixed_scale:
            capture = input_obj.get('original_image')
            overlay = Overlay('detectObject', capture.shape[1], capture.shape[0], pre_image_key='input')
            overlay.images['capture'] = capture
            overlay.images['input'] = screencap_im_bgr
            input_key = 'input'
        else:
            overlay = Overlay('detectObject', input_w, input_h)
            overlay.images['capture'] = screencap_im_bgr
            input_key = 'capture'

        layers = [{'op': 'image', 'image': input_key, 'at': [0, 0]}]
        uses_template = False
        best_point_xy_absolute = None
        best_point_score = 0

        if detect_action_type == "floatingObject":
            if len(matches) > 0:
                best_point_xy_absolute = int_point(matches[0]['point'])
                best_point_score = float(matches[0]['score'])
            else:
                # Nothing met the threshold: show the template faintly at the
                # best scoring point, boxed in red scaled by the score.
                best = ImageMatcher.best_candidate(match_result)
                if best is not None:
                    best_point_xy_relative, best_point_score = best
                    best_point_xy_absolute = [
                        best_point_xy_relative[0] + input_x,
                        best_point_xy_relative[1] + input_y
                    ]
                    box_w, box_h = ImageMatcher.adjust_box_to_bounds(best_point_xy_relative, w, h, input_w, input_h, 2)
                    uses_template = True
                    layers.append({'op': 'group', 'opacity': 0.3, 'layers': [{
                        'op': 'image', 'image': 'template',
                        'at': list(best_point_xy_relative), 'src': [0, 0, int(box_w), int(box_h)]
                    }]})
                    layers.append({
                        'op': 'rect',
                        'p1': list(best_point_xy_relative),
                        'p2': [int(best_point_xy_relative[0] + box_w), int(best_point_xy_relative[1] + box_h)],
                        'color': bgr_to_hex((0, 0, int((255 * best_point_score + 255) / 2))),
                        'thickness': 2
                    })

        # Precompute match geometry once per match
        match_data = []
        for match_obj in matches:
            if match_obj['score'] < threshold:
                continue
            match_point_xy_absolute = tuple(map(int, match_obj['point']))
            match_point_xy_relative = (
                int(match_point_xy_absolute[0] - input_x),
                int(match_point_xy_absolute[1] - input_y)
            )
            box_w, box_h = ImageMatcher.adjust_box_to_bounds(
                match_point_xy_relative,
                w, h,
                input_w, input_h, 2
            )
            match_data.append((match_point_xy_relative, int(box_w), int(box_h), float(match_obj['score'])))

        if 'maxMatches' in detectObject['actionData'] and str(detectObject['actionData']['maxMatches']).isdigit():
            max_matches = int(detectObject['actionData']['maxMatches'])
        else:
            max_matches = 1

        if len(match_data) > 0:
            # Templates at half strength (floatingObject only), then the match
            # areas washed red. The red boxes cover every pasted template, so
            # drawing them over the blended result matches blending both at once.
            if detect_action_type == "floatingObject":
                uses_template = True
                layers.append({'op': 'group', 'opacity': 0.5, 'layers': [
                    {'op': 'image', 'image': 'template', 'at': list(pt), 'src': [0, 0, box_w, box_h]}
                    for pt, box_w, box_h, score in match_data
                ]})
            layers.append({'op': 'group', 'opacity': 0.5, 'layers': [
                {
                    'op': 'rect', 'p1': list(pt), 'p2': [pt[0] + box_w, pt[1] + box_h],
                    'color': bgr_to_hex((0, 0, 255)), 'thickness': -1
                }
                for pt, box_w, box_h, score in match_data
            ]})

        # Blue outline around the first max_matches, brighter for higher scores.
        for pt, box_w, box_h, score in match_data[:max_matches]:
            layers.append({
                'op': 'rect', 'p1': list(pt), 'p2': [pt[0] + box_w, pt[1] + box_h],
                'color': bgr_to_hex((int((255 * score + 255) / 2), 0, 0)), 'thickness': 2
            })

        if uses_template:
            overlay.images['template'] = screencap_search_bgr

        if fixed_scale:
            overlay.layers.append({'op': 'image', 'image': 'capture', 'at': [0, 0]})
            # original_image_blurred is this same blur of the capture.
            if input_obj.get('original_image_blurred') is not None:
                overlay.layers.append({'op': 'blur', 'kernel': 31})
            overlay.layers.append({
                'op': 'frame', 'at': [input_x, input_y], 'width': input_w, 'height': input_h, 'layers': layers
            })
            overlay.layers.append({
                'op': 'rect', 'p1': [input_x, input_y], 'p2': [input_x + input_w, input_y + input_h],
                'color': bgr_to_hex((255, 0, 0)), 'thickness': 1
            })
        else:
            overlay.layers = layers

        overlay.result = {
            'matches': [
                {'x': pt[0] + input_x, 'y': pt[1] + input_y, 'width': box_w, 'height': box_h, 'score': score}
                for pt, box_w, box_h, score in match_data
            ],
            'best': (
                {'x': best_point_xy_absolute[0], 'y': best_point_xy_absolute[1], 'score': best_point_score}
                if best_point_xy_absolute is not None else None
            ),
        }
        return overlay

    # def produce_logistic_matches(self, screencap_im, screencap_search, screencap_mask, logs_path, assets_folder, threshold=0.7):
    #     # https://towardsdatascience.com/logistic-regression-using-python-sklearn-numpy-mnist-handwriting-recognition-matplotlib-a6b31e2b166a
    #     # https://stackoverflow.com/questions/5953373/how-to-split-image-into-multiple-pieces-in-python#:~:text=Copy%20the%20image%20you%20want%20to%20slice%20into,an%20image%20split%20with%20two%20lines%20of%20code
    #
    #     logistic_model = LogisticRegression()
    #     grayscale_screencap = cv2.cvtColor(screencap_im.copy(), cv2.COLOR_RGB2GRAY)
    #     # script_logger.log(grayscale_screencap.shape)
    #     h,w = screencap_search.shape[:-1]
    #     imgs = []
    #     labels = []
    #     positive_examples = glob.glob(assets_folder + '/positiveExamples/*-img.png')
    #     negative_examples = glob.glob(assets_folder + '/negativeExamples/*-img.png')
    #     for positive_example in positive_examples:
    #         imgs.append(np.asarray(cv2.cvtColor(np.asarray(Image.open(positive_example)), cv2.COLOR_RGB2GRAY)).flatten())
    #         labels.append(1)
    #     for negative_example in negative_examples:
    #         imgs.append(np.asarray(cv2.cvtColor(np.asarray(Image.open(negative_example)), cv2.COLOR_RGB2GRAY)).flatten())
    #         labels.append(0)
    #     logistic_model.fit(imgs, labels)
    #     script_logger.log(screencap_im.shape)
    #     script_logger.log(h)
    #     script_logger.log(w)
    #     # script_logger.log(screencap_im[0:h, 0:w].shape)
    #     img_tiles = np.array([grayscale_screencap[y:y + h, x:x + w].flatten() for y in range(0, (grayscale_screencap.shape[0] - h)) for x in range(0, (grayscale_screencap.shape[1] - w))])
    #     script_logger.log(img_tiles.shape)
    #     # logistic_model.predict(img_tiles).reshape(screencap_im.shape[0] - h, screencap_im.shape[1] - w)
    #
    #     script_logger.log(screencap_search.shape)
    #     # script_logger.log(screen_tiles)
    #     # for tile in enumerate(tiles):
    #     exit(0)
    #     return None,None,None



    # @staticmethod
    # def preprocess_scaled_match_object(state, detectObject):
    #     def createScaleFunction(scaleAction):
    #         return lambda x,y : scaleAction["actionData"]["xCoefficient"] * x + scaleAction["actionData"]["yCoefficient"] * y + scaleAction["actionData"]["constantTerm"]
    #     heightScaleAction = state_eval(detectObject["actionData"]["heightScale"], {}, state)
    #     heightScale = createScaleFunction(heightScaleAction)
    #     widthScaleAction = state_eval(detectObject["actionData"]["widthScale"], {}, state)
    #     widthScale = createScaleFunction(widthScaleAction)
    #     source_width = heightScaleAction["actionData"]["sourceWidth"]
    #     source_height = heightScaleAction["actionData"]["sourceHeight"]
    #     scaled_template_heights = np.zeros((source_height, source_width))
    #     scaled_template_widths = np.zeros((source_height, source_width))
    #     scaled_templates = np.empty((source_height, source_width), dtype=object)
    #     scaled_template_masks = np.empty((source_height, source_width), dtype=object)
    #     scaled_template_mask_sizes = np.zeros((source_height, source_width))
    #     scaled_template_output_masks = np.empty((source_height, source_width), dtype=object)
    #     scaled_template_output_masks_single_channel = np.empty((source_height, source_width), dtype=object)
    #
    #
    #     for y_index in range(0, source_height):
    #         for x_index in range(0, source_width):
    #             template_height = heightScale(x_index,y_index)
    #             template_width = widthScale(x_index,y_index)
    #             template_height = template_height if (y_index + template_height < source_height) else 0
    #             template_width = template_width if (x_index + template_width < source_width) else 0
    #             scaled_template_heights[y_index, x_index] = template_height
    #             scaled_template_widths[y_index, x_index] = template_width
    #             if template_width != 0 and template_height != 0:
    #                 scaled_templates[y_index, x_index] = cv2.resize(detectObject["actionData"]["positiveExamples"][0]["img"], (template_height, template_width), interpolation=cv2.INTER_LINEAR)
    #                 scaled_template_masks[y_index, x_index] = cv2.resize(detectObject["actionData"]["positiveExamples"][0]["mask"], (template_height, template_width), interpolation=cv2.INTER_LINEAR)
    #                 scaled_template_mask_sizes[y_index, x_index] = np.count_nonzero(detectObject["actionData"]["positiveExamples"][0]["mask_single_channel"]) * 3 * 255
    #                 scaled_template_output_masks = cv2.resize(detectObject["actionData"]["positiveExamples"][0]["outputMask"], (template_height, template_width), interpolation=cv2.INTER_LINEAR)
    #                 scaled_template_output_masks_single_channel = cv2.resize(detectObject["actionData"]["positiveExamples"][0]["outputMask_single_channel"], (template_height, template_width), interpolation=cv2.INTER_LINEAR)
    #             else:
    #                 scaled_templates[y_index, x_index] = None
    #                 scaled_template_masks[y_index, x_index] = None
    #                 scaled_template_mask_sizes[y_index, x_index] = 0
    #                 scaled_template_output_masks = None
    #                 scaled_template_output_masks_single_channel = None
    #
    #     detectObject["actionData"]["scaled_templates"] = scaled_templates
    #     detectObject["actionData"]["scaled_template_heights"] = scaled_template_heights
    #     detectObject["actionData"]["scaled_template_widths"] = scaled_template_widths
    #     detectObject["actionData"]["scaled_template_masks"] = scaled_template_masks
    #     detectObject["actionData"]["scaled_template_mask_sizes"] = scaled_template_mask_sizes
    #     detectObject["actionData"]["scaled_template_output_masks"] = scaled_template_output_masks
    #     detectObject["actionData"]["scaled_template_output_masks_single_channel"] = scaled_template_output_masks_single_channel
    #     return detectObject




    # @staticmethod
    # def produce_scaled_template_matches(detectObject, screencap_im_bgr, screencap_search_bgr, screencap_outputmask_bgr,
    #                              logs_path, threshold=0.96, use_color=True, use_mask=True, script_mode='test'):
    #     for y_index in range(0, detectObject["actionData"]["scaled_template_heights"].shape[0]):
    #         for x_index in range(0, detectObject["actionData"]["scaled_template_heights"].shape[1]):
    #             scaled_template = detectObject["actionData"]["scaled_templates"][y_index, x_index]
    #             if scaled_template is not None:
    #                 template_height = detectObject["actionData"]["scaled_template_heights"][y_index, x_index]
    #                 template_width = detectObject["actionData"]["scaled_template_widths"][y_index, x_index]
    #                 template_mask = detectObject["actionData"]["scaled_template_masks"][y_index, x_index]
    #                 template_mask_size = detectObject["actionData"]["scaled_template_mask_sizes"][y_index, x_index]
    #                 screencap_masked = cv2.bitwise_and(
    #                     screencap_im_bgr[y_index:y_index+template_height, x_index:x_index+template_width],
    #                     template_mask
    #                 )
    #                 ssim_coeff = masked_mse(screencap_masked, screencap_search_bgr, template_mask_size)

