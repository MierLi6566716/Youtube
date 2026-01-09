from flask import Flask, render_template, request, jsonify, send_file
from pathlib import Path
import os
from werkzeug.utils import secure_filename
from werkzeug.exceptions import RequestEntityTooLarge

from automation import (
    edge_tts_to_file,
    elevenlabs_tts_to_file,
    probe_duration_seconds,
    convert_any_image_to_jpg,   # make sure automation.py defines this alias (below)
    burn_title_on_image,
    build_intro_slideshow_then_video,
    youtube_upload_video,
    youtube_set_thumbnail,
)

app = Flask(__name__)
app.config["UPLOAD_FOLDER"] = Path("uploads")
app.config["OUTPUT_FOLDER"] = Path("outputs")

# ✅ Increase if needed (mp4 can be big)
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024  # 1GB

app.config["UPLOAD_FOLDER"].mkdir(exist_ok=True)
app.config["OUTPUT_FOLDER"].mkdir(exist_ok=True)


@app.errorhandler(RequestEntityTooLarge)
def handle_file_too_large(e):
    return jsonify({
        "success": False,
        "error": "上传文件太大（超过服务器限制）。请压缩文件或提高 MAX_CONTENT_LENGTH。"
    }), 413


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/generate_video", methods=["POST"])
def generate_video():
    try:
        narration_text = request.form.get("narration_text", "").strip()
        if not narration_text:
            return jsonify({"success": False, "error": "请填写旁白文本"}), 400

        video_title = request.form.get("video_title", "").strip()
        video_description = request.form.get("video_description", "").strip()

        thumbnail_line1 = request.form.get("thumbnail_line1", "").strip()
        thumbnail_line2 = request.form.get("thumbnail_line2", "").strip()

        privacy_status = request.form.get("privacy_status", "unlisted").strip()
        upload_to_youtube = request.form.get("upload_to_youtube", "true") == "true"

        transition_sec = float(request.form.get("transition_sec", "2.0"))

        # ----------------------------
        # 1) Save + normalize slides to JPG (fixes ffmpeg invalid png issue)
        # ----------------------------
        slide_jpgs = []
        for i in range(1, 6):
            f = request.files.get(f"slide_{i}")
            if not f or not f.filename:
                return jsonify({"success": False, "error": "请上传全部5张幻灯片图片"}), 400

            # Keep extension for better format detection
            safe_name = secure_filename(f.filename) or f"slide_{i}"
            ext = Path(safe_name).suffix.lower() or ".img"
            raw_path = app.config["UPLOAD_FOLDER"] / f"slide_{i}_raw{ext}"
            f.save(raw_path)

            jpg_path = app.config["UPLOAD_FOLDER"] / f"slide_{i}.jpg"
            convert_any_image_to_jpg(raw_path, jpg_path)
            slide_jpgs.append(jpg_path)

        # ----------------------------
        # 2) Save main MP4 video (force ASCII filename to avoid unicode path issues)
        # ----------------------------
        video_file = request.files.get("main_video")
        if not video_file or not video_file.filename:
            return jsonify({"success": False, "error": "请上传后续 MP4 主视频（main_video）"}), 400

        main_video_path = app.config["UPLOAD_FOLDER"] / "main_video.mp4"
        video_file.save(main_video_path)

        # ----------------------------
        # 3) Generate narration audio
        # ----------------------------
        narration_path = app.config["OUTPUT_FOLDER"] / "narration.mp3"
        try:
            edge_tts_to_file(narration_text, narration_path)
        except Exception as e:
            print("Edge TTS 失败，回退 ElevenLabs:", e)
            elevenlabs_tts_to_file(narration_text, narration_path)

        narration_duration = probe_duration_seconds(narration_path)
        main_video_duration = probe_duration_seconds(main_video_path)

        print(f"旁白时长: {narration_duration:.2f}s | 主视频时长: {main_video_duration:.2f}s")

        # ----------------------------
        # 4) Build thumbnail from slide 1
        # ----------------------------
        thumbnail_path = app.config["OUTPUT_FOLDER"] / "thumbnail.jpg"
        if thumbnail_line1 or thumbnail_line2:
            burn_title_on_image(
                image_path=slide_jpgs[0],
                title_line1=thumbnail_line1,
                title_line2=thumbnail_line2,
                output_path=thumbnail_path,
                font_size=140,
                border_width=12,
            )
        else:
            import shutil
            shutil.copy(slide_jpgs[0], thumbnail_path)

        # ----------------------------
        # 5) Build final video:
        #    Intro slideshow (only during narration) -> xfade -> main mp4 video
        # ----------------------------
        output_video = app.config["OUTPUT_FOLDER"] / "final_video.mp4"

        build_intro_slideshow_then_video(
            slide_paths=slide_jpgs,
            narration_path=narration_path,
            narration_text=narration_text,
            main_video_path=main_video_path,
            output_video_path=output_video,
            narration_duration_sec=narration_duration,
            transition_sec=transition_sec,
            width=1280,
            height=720,
        )

        response_data = {
            "success": True,
            "video_path": "final_video.mp4",
            "download_url": "/download/final_video.mp4",
            "message": "视频已成功生成！"
        }

        # ----------------------------
        # 6) Optional YouTube upload
        # ----------------------------
        if upload_to_youtube:
            try:
                video_id = youtube_upload_video(output_video, video_title, video_description, privacy_status)
                youtube_set_thumbnail(video_id, thumbnail_path)
                response_data["video_id"] = video_id
                response_data["video_url"] = f"https://www.youtube.com/watch?v={video_id}"
                response_data["message"] = "视频已成功生成并上传到 YouTube！"
            except Exception as e:
                print("YouTube 上传失败:", e)
                response_data["message"] = f"视频已生成，但 YouTube 上传失败: {str(e)}"

        return jsonify(response_data)

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/download/<filename>")
def download_file(filename):
    file_path = app.config["OUTPUT_FOLDER"] / filename
    if file_path.exists():
        return send_file(
            file_path,
            as_attachment=True,
            download_name=filename,
            mimetype="video/mp4"
        )
    return jsonify({"success": False, "error": "文件不存在"}), 404


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    try:
        from waitress import serve
        print(f"使用 Waitress 服务器运行在端口 {port}...")
        serve(app, host="0.0.0.0", port=port, threads=4)
    except ImportError:
        print("Waitress 未安装，使用 Flask 开发服务器...")
        app.run(debug=True, host="0.0.0.0", port=port)
