from io import BytesIO
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import _generate_scene_image, build_image_workflow, validate_story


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
        with self.assertRaisesRegex(ValueError, "between 3 and 7"):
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

    def test_image_workflow_uses_character_art_and_excludes_text(self):
        story = {
            "title": "The Last Train",
            "characters": [{"name": "Mara", "appearance": "Short black hair and a red scarf."}],
        }
        scene = {"visual": "Mara waits on a rainy station platform."}
        workflow = build_image_workflow(story, scene, 0)
        self.assertEqual(workflow["4"]["inputs"]["width"], 640)
        self.assertEqual(workflow["4"]["inputs"]["height"], 384)
        positive = workflow["2"]["inputs"]["text"]
        negative = workflow["3"]["inputs"]["text"]
        self.assertIn("Short black hair and a red scarf", positive)
        self.assertIn("Mara waits on a rainy station", positive)
        self.assertIn("no subtitles", positive)
        self.assertIn("lyrics", negative)
        self.assertNotIn("drawtext", str(workflow).lower())
        self.assertEqual(workflow["7"]["class_type"], "SaveImage")

    def test_saves_generated_comfy_image_to_project_artwork(self):
        image_buffer = BytesIO()
        Image.new("RGB", (640, 384), (20, 40, 60)).save(image_buffer, format="PNG")
        image_response = BytesIO(image_buffer.getvalue())
        history = {
            "prompt-id": {
                "outputs": {
                    "7": {
                        "images": [
                            {"filename": "scene.png", "subfolder": "", "type": "output"}
                        ]
                    }
                }
            }
        }
        story = {
            "title": "The Last Train",
            "characters": [{"name": "Mara", "appearance": "Short black hair and a red scarf."}],
        }
        scene = {"visual": "Mara waits on a rainy station platform."}
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "scene-01.jpg"
            with patch("app._comfy_json", side_effect=[{"prompt_id": "prompt-id"}, history]):
                with patch("app.urllib.request.urlopen", return_value=image_response):
                    _generate_scene_image(story, scene, 0, destination)
            self.assertTrue(destination.is_file())
            with Image.open(destination) as generated:
                self.assertEqual(generated.size, (640, 384))
                self.assertEqual(generated.format, "JPEG")


if __name__ == "__main__":
    unittest.main()
