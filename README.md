# Play videos in IDA Pro!

Generate source frames with ffmpeg:
```
$ ffmpeg -i ".\badapple.mp4" -vf "fps=30,scale=360:720,format=gray" -vsync vfr frames/%06d.pgm
```

Generate binary:
```
$ python vid2ida_graph_fasm.py --frames_glob "./data/frames/*.pgm" --tile 4 --build --assembler fasm --frames_per_file 1 --parallel 30 --out_dir "output_test" --max_frames 10
```

Then use the scripts from ida_scripts to play.

export_video will render a video without skipping any frames and may take a while to finish (it will just jump to each frame and take a screenshot of the program)

live_play is for live playing. Might skip frames but it turns IDA into a literaly video player (you can skip, go back and pause etc...)


[![Example (Bad apple!!)](https://img.youtube.com/vi/fZAar1hYAuY?si=QOmG19VzEUNDZB2-/0.jpg)](https://www.youtube.com/watch?v=fZAar1hYAuY?si=QOmG19VzEUNDZB2-)

