from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import subprocess
import wave
from array import array
from PIL import Image, ImageDraw
from studio_brand import aligned_headline, branded_thumbnail, presenter_clip, presenter_poses, read_phonemes, _presenter_frame, _presenter_faces, _blink, _studio_face, _eyes, _frame_studio, _eye_motion, presenter_motion
from studio_thumbnail_art import make_prader_willi_thumbnail

class ThumbnailArtworkTests(unittest.TestCase):
    def test_channel_templates_keep_topic_in_a_separate_region(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cover.jpg"
            for ratio, size in [("16:9", (1280, 720)), ("9:16", (1080, 1920))]:
                branded_thumbnail("Why AI Misses Sepsis", path, ratio)
                with Image.open(path) as first:
                    original = first.copy()
                branded_thumbnail("Learning Without Notes", path, ratio)
                with Image.open(path) as second:
                    self.assertEqual(second.size, size)
                    region = (800, 0, 1280, 720) if ratio == "16:9" else (0, 960, 1080, 1920)
                    self.assertEqual(original.crop(region).tobytes(), second.crop(region).tobytes())
                    self.assertNotEqual(original.tobytes(), second.tobytes())
                    self.assertLess(path.stat().st_size, 2_000_000)

    def test_long_topic_is_not_replaced_by_an_unrelated_fragment(self):
        title = "How AI-Assisted Radiographs Are Improving Dental Caries Detection Accuracy"
        self.assertEqual(aligned_headline(title, "Automated Tooth Scan"), title)
        self.assertEqual(aligned_headline(title, "How Radiographs Improve Dental Caries Detection"),
                         "How Radiographs Improve Dental Caries Detection")
        from studio_brand import _headline_layout
        lines, font, _ = _headline_layout(title, 734, 518, 134)
        self.assertEqual(" ".join(lines), title)
        self.assertGreaterEqual(font.size, 68)

    def test_phoneme_alignment_respects_tempo_and_closed_consonants(self):
        import json
        with TemporaryDirectory() as directory:
            pcm = Path(directory) / "voice.wav"
            # Full-volume audio throughout, but bilabial closures must be closed.
            with wave.open(str(pcm), "wb") as audio:
                audio.setparams((1, 2, 48000, 0, "NONE", ""))
                audio.writeframes(array("h", [3000] * 48000).tobytes())
            pcm.with_suffix(".visemes.json").write_text(json.dumps([[0, .4, "m"], [.4, .8, "ɑ"], [.8, 1.2, "u"], [1.2, 2, "f"]]))
            poses = presenter_poses(pcm, 0, 30, read_phonemes(pcm, 2))
            self.assertEqual(len(poses), 30)
            self.assertTrue(all(level == 0 for _, level in poses[:6]))
            self.assertEqual(poses[9][0], "open")
            self.assertEqual(poses[15][0], "round")
            self.assertEqual(poses[22][0], "teeth")
            self.assertGreater(poses[9][1], poses[22][1])

    def test_presenter_uses_final_audio_offset_and_rests_during_silence(self):
        with TemporaryDirectory() as directory:
            pcm = Path(directory) / "scene.wav"
            clip = pcm.with_suffix(".mp4")
            with wave.open(str(pcm), "wb") as audio:
                audio.setparams((2, 2, 48000, 0, "NONE", ""))
                audio.writeframes(bytes(48000 * 4))
                audio.writeframes(array("h", [3000, -3000] * 24000).tobytes())
                audio.writeframes(bytes(24000 * 4))
            presenter_clip(clip, pcm, start_frame=30, frames=30, portrait=False)
            # Compare centre-mouth pixels early and late in this one-second cut.
            decoded = subprocess.check_output([
                "ffmpeg", "-v", "error", "-i", str(clip), "-vf", "crop=54:30:356:210",
                "-pix_fmt", "gray", "-threads", "1", "-f", "rawvideo", "-",
            ])
            stride = 54 * 30
            self.assertEqual(len(decoded), 30 * stride)
            speaking = decoded[5 * stride:6 * stride]
            silent = decoded[25 * stride:26 * stride]
            self.assertGreater(sum(abs(a - b) for a, b in zip(speaking, silent)), 1000)

    def test_photographic_mouth_teeth_blinks_and_local_head_motion(self):
        face=_studio_face()
        closed=_presenter_faces()[("open",0)]
        opened=_presenter_faces()[("open",24)]
        def tooth_count(im):
            return sum(1 for r,g,b in im.crop((361,325,441,350)).getdata()
                       if r>160 and g>130 and b>105 and r-b<95)
        self.assertGreater(tooth_count(opened),tooth_count(closed)+40)
        blink=_blink(face,1)
        self.assertNotEqual(blink.crop((305,210,366,244)).tobytes(),face.crop((305,210,366,244)).tobytes())
        a,b=(_presenter_frame(("open",10),i,False) for i in (3,59))
        self.assertNotEqual(a.crop((270,30,500,305)).tobytes(),b.crop((270,30,500,305)).tobytes())
        self.assertEqual(a.crop((0,0,40,50)).tobytes(),b.crop((0,0,40,50)).tobytes())

    def test_landscape_camera_preserves_proportions_including_shoulders(self):
        # Identical geometric markers near the head and outer shoulders must
        # retain the same horizontal/vertical scale in the widescreen shot.
        face = Image.new("RGBA", (800,800))
        draw = ImageDraw.Draw(face)
        for cx in (90,400,710):
            draw.rectangle((cx-25,140,cx+25,190),fill=(255,0,255,255))
        shot = _frame_studio(face, False)
        for cx in (166,384,603):
            marker = [(x,y) for x in range(cx-30,cx+31) for y in range(100,165)
                      if shot.getpixel((x,y)) == (255,0,255)]
            self.assertTrue(marker)
            width = max(x for x,y in marker)-min(x for x,y in marker)
            height = max(y for x,y in marker)-min(y for x,y in marker)
            self.assertLessEqual(abs(width-height),2)

    def test_phone_transitions_and_gaze_are_continuous(self):
        with TemporaryDirectory() as directory:
            pcm=Path(directory)/"voice.wav"
            with wave.open(str(pcm),"wb") as audio:
                audio.setparams((1,2,48000,0,"NONE",""))
                audio.writeframes(array("h",[3000]*48000).tobytes())
            marks=[(0,.25,"a"),(.25,.50,"u"),(.50,.70,"m"),(.70,1.,"i")]
            poses=presenter_motion(pcm,0,30,marks)
            self.assertTrue(all(p.opening==0 for p in poses[15:21]))
            self.assertGreater(poses[3].opening,poses[10].opening)
            self.assertGreater(poses[3].width,poses[10].width)
            self.assertGreater(poses[25].width,poses[10].width)
            self.assertNotEqual(poses[6].width,poses[3].width)
            self.assertGreater(len({round(p.opening,3) for p in poses}),5)
            marked=presenter_motion(pcm,0,30,[(0,.1,"ˈ"),(.1,.4,"a"),(.4,.6,"ː"),(.6,.8,"m"),(.8,1,".")])
            self.assertTrue(all(p.opening>0 for p in marked[:18]))
            self.assertTrue(all(p.opening==0 for p in marked[18:]))

        face=_studio_face()
        shifted=_eyes(face,0,1.9,.5)
        self.assertNotEqual(shifted.crop((305,210,366,244)).tobytes(),face.crop((305,210,366,244)).tobytes())
        self.assertEqual(shifted.crop((0,0,250,180)).tobytes(),face.crop((0,0,250,180)).tobytes())
        self.assertGreater(_eye_motion(1.24)[0],.9)
        self.assertEqual(_eye_motion(3)[0],0)
        self.assertNotEqual(_eye_motion(3)[2],_eye_motion(6)[2])

    def test_prader_willi_thumbnail_is_supported_jpeg(self):
        with TemporaryDirectory() as directory:
            for ratio, size in [("16:9", (1280, 720)), ("9:16", (1080, 1920))]:
                image = Path(directory) / "thumbnail.jpg"
                make_prader_willi_thumbnail(image, ratio=ratio)
                with Image.open(image) as poster:
                    self.assertEqual(poster.size, size)
                    self.assertEqual(poster.format, "JPEG")
                self.assertGreater(image.stat().st_size, 0)
                self.assertLess(image.stat().st_size, 2_000_000)

if __name__ == "__main__":
    unittest.main()
