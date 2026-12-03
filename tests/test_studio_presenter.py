import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave
import sys
import venv
import numpy as np
from studio_presenter import extract_window, presenter_clip, validate_clip
from studio_subscription import presenter_shot_plan


class SeatedPresenterTests(unittest.TestCase):
    def test_model_launch_retains_the_isolated_interpreter_environment(self):
        from studio_presenter import runtime
        with TemporaryDirectory() as temporary:
            root=Path(temporary);environment=root/"venv";model=root/"model"
            venv.EnvBuilder(with_pip=False,symlinks=True).create(environment)
            model.mkdir();(model/"inference.py").touch()
            launcher=environment/"bin/python"
            with patch.dict(os.environ,{"STUDIO_PRESENTER_HOME":str(model),
                                        "STUDIO_PRESENTER_PYTHON":str(launcher)}):
                _,python=runtime()
            prefix=subprocess.check_output([str(python),"-c","import sys; print(sys.prefix)"],text=True).strip()
            self.assertEqual(Path(prefix),environment)
            self.assertEqual(python,launcher)

    def test_final_pcm_offset_and_context_preserve_stereo_samples(self):
        with TemporaryDirectory() as directory:
            source,target=(Path(directory)/n for n in ("source.wav","cut.wav"))
            samples=np.arange(48000*2,dtype=np.int16).reshape(-1,2)
            with wave.open(str(source),"wb") as audio:
                audio.setparams((2,2,48000,0,"NONE",""));audio.writeframes(samples.tobytes())
            extract_window(source,target,15,6)
            with wave.open(str(target),"rb") as audio:
                actual=np.frombuffer(audio.readframes(audio.getnframes()),dtype=np.int16).reshape(-1,2)
            np.testing.assert_array_equal(actual,samples[14400:43200])
            extract_window(source,target,0,6)
            with wave.open(str(target),"rb") as audio:
                actual=np.frombuffer(audio.readframes(audio.getnframes()),dtype=np.int16).reshape(-1,2)
            self.assertEqual(len(actual),28800);self.assertFalse(actual[:9600].any())
            np.testing.assert_array_equal(actual[9600:],samples[:19200])

    def test_missing_model_never_falls_back_to_photo_warp(self):
        with TemporaryDirectory() as directory,patch.dict(os.environ,{
            "STUDIO_PRESENTER_HOME":directory,"STUDIO_PRESENTER_PYTHON":directory+"/missing"}):
            output=Path(directory)/"host.mp4"
            with self.assertRaisesRegex(RuntimeError,"runtime is missing"):
                presenter_clip(output,Path(directory)/"audio.wav",0,30,False)
            self.assertFalse(output.exists())

    def test_presenter_is_not_scheduled_between_complete_footage(self):
        narration="Here is the evidence. The results require further research."
        cues=[(0,3,"Here is the evidence."),(3,9,"The results require further research.")]
        windows=presenter_shot_plan(cues,9,5,narration)
        self.assertEqual(sum(n for n,_,_ in windows),270)
        self.assertFalse(any(host for _,_,host in windows))
        text="Before. Subscribe to LenxiQ for more. After."
        cues=[(0,2,"Before."),(2,6,"Subscribe to LenxiQ for more."),(6,8,"After.")]
        self.assertEqual([(n,h) for n,_,h in presenter_shot_plan(cues,8,5,text)],
                         [(60,False),(120,True),(60,False)])

    def test_25fps_model_output_keeps_exact_timing_in_both_formats_and_reuses_cache(self):
        import studio_presenter
        real_run=studio_presenter._run
        with TemporaryDirectory(dir=".") as temporary:
            directory=Path(os.path.relpath(temporary));pcm=directory/"voice.wav"
            with wave.open(str(pcm),"wb") as audio:
                audio.setparams((1,2,48000,0,"NONE",""));audio.writeframes(bytes(48000*2))
            calls=[]
            def render(command,**kwargs):
                if "inference.py" not in command:
                    return real_run(command,**kwargs)
                for option in ("--source_image", "--driven_audio", "--result_dir"):
                    self.assertTrue(Path(command[command.index(option)+1]).is_absolute())
                calls.append(command);self.assertNotIn("--still",command)
                self.assertEqual(command[command.index("--preprocess")+1],"full")
                result=Path(command[command.index("--result_dir")+1]);result.mkdir()
                source=command[command.index("--source_image")+1]
                size="942x1672" if "portrait" in source else "1280x720"
                subprocess.run(["ffmpeg","-v","error","-y","-f","lavfi","-i",
                    f"testsrc2=s={size}:r=25:d=1.4","-threads","1",str(result/"host.mp4")],check=True)
            with patch("studio_presenter.runtime",return_value=(directory,Path("python"))),patch("studio_presenter._run",side_effect=render):
                for portrait,size in [(False,(768,432)),(True,(432,768))]:
                    output=directory/f"host-{portrait}.mp4"
                    presenter_clip(output,pcm,0,30,portrait);validate_clip(output,30,size)
                    presenter_clip(output,pcm,0,30,portrait)
                    with self.assertRaisesRegex(RuntimeError,"validation"):
                        validate_clip(output,31,size)
                self.assertEqual(len(calls),2)


if __name__ == "__main__":
    unittest.main()
