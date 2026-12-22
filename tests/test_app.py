import unittest

from app import CLIP_FRAMES, build_video_workflow, split_workflow, validate_story


class ValidateStoryTests(unittest.TestCase):
    def test_accepts_valid_story_json(self):
        raw = """{
          "logline": "A traveler finds a way home.",
          "characters": [{"name": "Mara", "appearance": "Short black hair and a red scarf."}],
          "scenes": [
            {"heading": "A departure", "visual": "A quiet station at sunrise.", "voiceover": "Mara boards the last train."},
            {"heading": "A detour", "visual": "Rain crosses the window.", "voiceover": "The train turns toward the coast."},
            {"heading": "A return", "visual": "Dawn reaches the harbor.", "voiceover": "She finally understands where home is."}
          ]
        }"""
        story = validate_story(raw, "The Last Train")
        self.assertEqual(story["title"], "The Last Train")
        self.assertEqual(len(story["scenes"]), 3)
        self.assertEqual(story["characters"][0]["name"], "Mara")
        self.assertIn("created_at", story)

    def test_accepts_json_fenced_response(self):
        raw = """```json
        {"logline":"A short story.","characters":[{"name":"Mara","appearance":"Red scarf."}],"scenes":[
          {"heading":"One","visual":"First view.","voiceover":"First line."},
          {"heading":"Two","visual":"Second view.","voiceover":"Second line."},
          {"heading":"Three","visual":"Final view.","voiceover":"Final line."}
        ]}
        ```"""
        self.assertEqual(len(validate_story(raw, "Test")["scenes"]), 3)

    def test_rejects_too_few_scenes(self):
        raw = '{"logline":"A story.","characters":[{"name":"Mara","appearance":"Red scarf."}],"scenes":[]}'
        with self.assertRaisesRegex(ValueError, "between 3 and 12"):
            validate_story(raw, "Test")

    def test_rejects_missing_voiceover(self):
        raw = """{"logline":"A story.","characters":[{"name":"Mara","appearance":"Red scarf."}],"scenes":[
          {"heading":"One","visual":"A view.","voiceover":"A line."},
          {"heading":"Two","visual":"A view.","voiceover":"A line."},
          {"heading":"Three","visual":"A view."}
        ]}"""
        with self.assertRaisesRegex(ValueError, "voiceover"):
            validate_story(raw, "Test")

    def test_requires_named_characters(self):
        raw = """{"logline":"A story.","characters":[],"scenes":[
          {"heading":"One","visual":"A view.","voiceover":"A line."},
          {"heading":"Two","visual":"A view.","voiceover":"A line."},
          {"heading":"Three","visual":"A view.","voiceover":"A line."}
        ]}"""
        with self.assertRaisesRegex(ValueError, "named characters"):
            validate_story(raw, "Test")

    def test_video_workflow_films_motion_with_the_same_character(self):
        story = {"title": "T", "characters": [{"name": "Mara", "appearance": "Red scarf."}]}
        workflow = build_video_workflow(story, {"visual": "The woman runs."}, 0, "ref.png")
        self.assertEqual(workflow["vace"]["inputs"]["length"], CLIP_FRAMES)
        self.assertEqual(workflow["vace"]["inputs"]["reference_image"], ["reference", 0])
        self.assertIn("Red scarf", workflow["positive"]["inputs"]["text"])
        self.assertIn("The woman runs", workflow["positive"]["inputs"]["text"])

    def test_character_portrait_is_a_single_frame(self):
        story = {"title": "T", "characters": [{"name": "Mara", "appearance": "Red scarf."}]}
        workflow = build_video_workflow(story, None, -1)
        self.assertEqual(workflow["vace"]["inputs"]["length"], 1)
        self.assertNotIn("reference", workflow)

    def test_decoding_runs_in_its_own_prompt(self):
        story = {"title": "T", "characters": [{"name": "Mara", "appearance": "Red scarf."}]}
        sampling, decoding = split_workflow(build_video_workflow(story, {"visual": "Runs."}, 0), "x.latent")
        self.assertNotIn("decode", sampling)
        self.assertEqual(sampling["latent"]["inputs"]["samples"], ["trim", 0])
        self.assertEqual(set(decoding), {"vae", "load", "decode", "save"})
        self.assertEqual(decoding["decode"]["inputs"]["samples"], ["load", 0])


if __name__ == "__main__":
    unittest.main()
