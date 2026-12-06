"""Server-side watermarked MP4 stitch/trim/export worker for SentryPod."""
import json
import math
import os
import subprocess
import threading
import time

import image_media


def prune_export_jobs(host):
    """清理超过 15 分钟或超出最新 3 份的已完成导出产物, 防止占用缓存盘。"""
    now = time.time()
    to_unlink = []
    with host.STITCH_LOCK:
        done_ids = []
        for jid, job in list(host.STITCH_JOBS.items()):
            st = job.get("state")
            if st == "running":
                continue
            done_at = job.get("done_at") or job.get("started_at") or 0
            if now - done_at > host.EXPORT_RETENTION_SECONDS:
                p = job.get("path")
                if p:
                    to_unlink.append(p)
                host.STITCH_JOBS.pop(jid, None)
            elif st == "done" and job.get("path"):
                done_ids.append((done_at, jid))
        done_ids.sort(reverse=True)
        for _t, jid in done_ids[3:]:
            job = host.STITCH_JOBS.pop(jid, None)
            if job and job.get("path"):
                to_unlink.append(job["path"])
    for p in to_unlink:
        try:
            if os.path.isfile(p):
                os.unlink(p)
        except OSError:
            pass


def cancel_export(host, job_id):
    """取消正在进行的导出/合成任务并立即终止 FFmpeg 子进程。"""
    proc = None
    out_path = None
    with host.STITCH_LOCK:
        job = host.STITCH_JOBS.get(job_id)
        if not job:
            return False, "任务不存在"
        ev = job.get("cancel")
        if ev is not None:
            ev.set()
        proc = job.get("proc")
        if job.get("state") == "running":
            job["state"] = "cancelled"
            job["stage"] = "已取消"
            job["done_at"] = time.time()
            out_path = job.get("out_path")
    if proc is not None:
        host.vpu_codec.kill_proc_tree(proc)
    if out_path:
        try:
            if os.path.isfile(out_path):
                os.unlink(out_path)
        except OSError:
            pass
    return True, "已取消合成"


def ffrun(host, cmd, timeout=900, job_id=None, cancel_ev=None):
    if cancel_ev is not None and cancel_ev.is_set():
        return -2, "已取消"
    try:
        pkw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if os.name == "posix":
            pkw["start_new_session"] = True
        p = subprocess.Popen(cmd, **pkw)
    except Exception as ex:
        return -1, str(ex)
    if job_id:
        with host.STITCH_LOCK:
            job = host.STITCH_JOBS.get(job_id)
            if job:
                job["proc"] = p
    try:
        with open("/proc/%d/oom_score_adj" % p.pid, "w") as f:
            f.write("800")
    except OSError:
        pass
    try:
        if cancel_ev is not None and cancel_ev.is_set():
            host.vpu_codec.kill_proc_tree(p)
            return -2, "已取消"
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        host.vpu_codec.kill_proc_tree(p)
        return -1, "转码超时"
    finally:
        if job_id:
            with host.STITCH_LOCK:
                job = host.STITCH_JOBS.get(job_id)
                if job and job.get("proc") is p:
                    job["proc"] = None
    if cancel_ev is not None and cancel_ev.is_set():
        return -2, "已取消"
    return p.returncode, (err or b"").decode("utf-8", "ignore")[-300:]


def export_worker(host, job_id, paths, out_path, total, wm, q="720p", meta=None, push_info=None):
    if paths and not isinstance(paths[0], (list, tuple)):
        cam_segs = [[(fp, 0.0, float(total or 0.0))] for fp in paths]
    else:
        cam_segs = [list(segs) for segs in paths]
    n = len(cam_segs)
    tmpdir = os.path.join(host.STITCH_DIR, "ex-" + job_id.replace("/", "_"))
    os.makedirs(tmpdir, exist_ok=True)
    with host.STITCH_LOCK:
        job = host.STITCH_JOBS.get(job_id)
        cancel_ev = job.get("cancel") if job else None

    def is_cancelled():
        return bool(cancel_ev is not None and cancel_ev.is_set())

    def setpct(v, stage=None):
        with host.STITCH_LOCK:
            job = host.STITCH_JOBS.get(job_id)
            if job and job.get("state") == "running":
                job["pct"] = max(0, min(99, int(v)))
                if stage is not None:
                    job["stage"] = stage

    def fail(msg):
        host.diag_incr("export_fail")
        host.diag_log("ERROR", "export", "export_fail", (msg or "ffmpeg 失败")[:300], job_id=job_id, q=q, wm=bool(wm), cams=n)
        with host.STITCH_LOCK:
            job = host.STITCH_JOBS.get(job_id)
            if job and job.get("state") != "cancelled":
                job["state"] = "error"
                job["err"] = (msg or "ffmpeg 失败")[:300]
                job["done_at"] = time.time()

    def build_trim_inputs(segs, vf_per_seg):
        in_args = []
        fc_parts = []
        for idx, (fp, ss, seg_dur) in enumerate(segs):
            if ss > 0.02:
                in_args += ["-ss", "%.3f" % ss]
            if seg_dur > 0.05:
                in_args += ["-t", "%.3f" % seg_dur]
            in_args += ["-i", host.ffmpeg_input_for(fp)]
            fc_parts.append("[%d:v]%s,setpts=PTS-STARTPTS[s%d]" % (idx, vf_per_seg, idx))
        if len(segs) == 1:
            return in_args, fc_parts, "[s0]"
        fc_parts.append("".join("[s%d]" % idx for idx in range(len(segs))) +
                        "concat=n=%d:v=1:a=0[vcat]" % len(segs))
        return in_args, fc_parts, "[vcat]"

    _exp_t0 = time.monotonic()
    host.diag_log("INFO", "export", "export_start", job_id=job_id, q=q, wm=bool(wm), cams=n, dur=round(float(total or 0), 1))
    try:
        if is_cancelled() or not cam_segs or not cam_segs[0]:
            return
        first_fp = cam_segs[0][0][0]
        sw, sh = host.probe_size(first_fp) or (1280, 960)
        sw, sh = max(2, int(sw)), max(2, int(sh))
        target = host.EXPORT_Q.get(q, 720)
        fps = 24
        if q == "orig":
            fps = max(24, min(30, int(round(host.probe_fps(first_fp)) or 24)))
        cell = []
        pos = []
        if n == 1:
            OH = max(96, int(round((target or sh) / 8.0)) * 8)
            OW = max(128, int(round(sw * float(OH) / sh / 8.0)) * 8)
        else:
            cols, rows = 2, (n + 1) // 2
            base = target or min(960, sh)
            h_align = 4 if rows == 2 else 8
            w_align = 4
            CH = max(max(48, h_align), int(round((base / float(rows)) / h_align)) * h_align)
            CW = max(64, int(round(sw * float(CH) / sh / w_align)) * w_align)
            px = CW * cols * CH * rows
            if px > 1400000:
                k = math.sqrt(1400000.0 / px)
                CH = max(max(48, h_align), int(round((CH * k) / h_align)) * h_align)
                CW = max(64, int(round(sw * float(CH) / sh / w_align)) * w_align)
            OW, OH = CW * cols, CH * rows
            cell = [(CW, CH)] * n
            pos = [((i % 2) * CW, (i // 2) * CH) for i in range(n)]
            if n == 3:
                cell[2] = (CW * 2, CH)
                pos[2] = (0, CH)

        push_max_kbps = None
        if push_info and total and float(total) > 0:
            # Stay cleanly under Feishu's 30MB (29.5MiB) limit including MP4 overhead & CBR variance
            push_max_kbps = max(450, int(27.0 * 8192.0 / float(total)))

        enc_cap = 86 if push_info else 99
        step1_cap = 62 if push_info else 70
        mode, codec = host.video_codec_prefs()

        ass = ""
        if wm:
            try:
                ev_meta = dict(meta) if isinstance(meta, dict) else {}
                if not ev_meta and isinstance(first_fp, str):
                    try:
                        with open(os.path.join(os.path.dirname(first_fp), "event.json"),
                                  encoding="utf-8", errors="ignore") as f:
                            ev_meta = json.load(f) or {}
                    except Exception:
                        ev_meta = {}
                wm_segs = [(fp, ss, seg_dur if seg_dur > 0 else (host.probe_duration(fp) or 0))
                           for fp, ss, seg_dur in cam_segs[0]]
                ass = host._wm_ass_multi(wm_segs, ev_meta, size=(OW, OH)) or ""
            except Exception:
                ass = ""
        if wm and not ass:
            fail("水印生成失败 (设备缺少中文字体?) — 请点「安装字体」后重试")
            return

        env = dict(os.environ)
        if ass:
            fcnf = host._wm_fontconf()
            if fcnf:
                env["FONTCONFIG_FILE"] = fcnf

        def _run_progress_cmd(run_cmd, base_pct, span_pct, est_bytes=0):
            pkw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
            if os.name == "posix":
                pkw["start_new_session"] = True
            p = subprocess.Popen(run_cmd, **pkw)
            with host.STITCH_LOCK:
                job = host.STITCH_JOBS.get(job_id)
                if job:
                    job["proc"] = p
            try:
                with open("/proc/%d/oom_score_adj" % p.pid, "w") as f:
                    f.write("800")
            except OSError:
                pass
            deadline = time.time() + max(600, (total or 60) * 40)
            saw_time = False
            try:
                for raw in p.stdout:
                    if is_cancelled():
                        host.vpu_codec.kill_proc_tree(p)
                        break
                    line = raw.decode("utf-8", "ignore").strip()
                    if line.startswith("out_time_us=") and total:
                        try:
                            done = int(line.split("=", 1)[1]) / 1000000.0
                            saw_time = True
                            setpct(base_pct + min(span_pct, done / float(total) * span_pct))
                        except ValueError:
                            pass
                    elif not saw_time and est_bytes > 0 and line.startswith("total_size="):
                        try:
                            sz_b = int(line.split("=", 1)[1])
                            if sz_b > 0:
                                setpct(base_pct + min(span_pct * 0.95, sz_b / float(est_bytes) * span_pct))
                        except ValueError:
                            pass
                    if time.time() > deadline:
                        host.vpu_codec.kill_proc_tree(p)
                        break
                err_txt = p.stderr.read().decode("utf-8", "ignore")
                rc = p.wait()
            finally:
                with host.STITCH_LOCK:
                    job = host.STITCH_JOBS.get(job_id)
                    if job and job.get("proc") is p:
                        job["proc"] = None
            return rc, err_txt

        hw_done = False
        if mode == "hw":
            hw_cmd = None
            if all(len(segs) == 1 for segs in cam_segs):
                if n == 1:
                    fp0, ss0, dur0 = cam_segs[0][0]
                    hw_cmd = host.vpu_codec.build_export_single_hw_cmd(
                        fp0, host.ffmpeg_input_for(fp0), out_path, ss0, dur0, OW, OH, fps,
                        ass, host._font_dir(), codec, q, host.FFMPEG_BIN, host.FFPROBE_BIN,
                        open_media_fn=host._open_media, max_kbps=push_max_kbps,
                    )
                elif 2 <= n <= 6:
                    cam_items = [(segs[0][0], host.ffmpeg_input_for(segs[0][0]), segs[0][1], segs[0][2]) for segs in cam_segs]
                    hw_cmd = host.vpu_codec.build_export_multicam_hw_cmd(
                        cam_items, tmpdir, out_path, cell, pos, OW, OH, fps,
                        ass, host._font_dir(), codec, q, host.FFMPEG_BIN, host.FFPROBE_BIN,
                        open_media_fn=host._open_media, max_kbps=push_max_kbps,
                    )
            elif 1 <= n <= 6:
                hw_cmd = host.vpu_codec.build_export_multiseg_hw_enc_cmd(
                    cam_segs, out_path, cell, pos, OW, OH, fps,
                    ass, host._font_dir(), codec, q, host.FFMPEG_BIN,
                    host.ffmpeg_input_for, max_kbps=push_max_kbps,
                )
            if hw_cmd:
                c_tag = "H.265" if codec == "h265" else "H.264"
                setpct(5, "正在 VPU 硬件加速合成 %s MP4…" % c_tag)
                est_kbps = host.vpu_codec.hw_export_bitrate_kbps(
                    OW, OH, fps, codec=codec, quality=q, max_kbps=push_max_kbps,
                )
                est_bytes = int(max(0.0, float(total or 0.0)) * est_kbps * 125.0)
                code, err = _run_progress_cmd(hw_cmd, 5, max(1, enc_cap - 5), est_bytes=est_bytes)
                if is_cancelled():
                    try:
                        if os.path.isfile(out_path):
                            os.unlink(out_path)
                    except OSError:
                        pass
                    return
                if code == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
                    hw_done = True
                else:
                    try:
                        if os.path.isfile(out_path):
                            os.unlink(out_path)
                    except OSError:
                        pass

        if not hw_done:
            small = []
            if n > 1:
                enc_step1 = host.vpu_codec.sw_encode_args(codec, preset="veryfast", crf=24, threads=2)
                for i, segs in enumerate(cam_segs):
                    if is_cancelled():
                        return
                    setpct(i / float(n) * step1_cap, "正在处理第 %d/%d 路画面…" % (i + 1, n))
                    sp = os.path.join(tmpdir, "c%d.mp4" % i)
                    cw, ch = cell[i] if i < len(cell) else (CW, CH)
                    vf = ("scale=%d:%d:force_original_aspect_ratio=increase,"
                          "crop=%d:%d,setsar=1,fps=%d" % (cw, ch, cw, ch, fps))
                    in_args, fc_parts, out_pad = build_trim_inputs(segs, vf)
                    cmd_one = ([host.FFMPEG_BIN, "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "2"]
                               + in_args + ["-filter_complex", ";".join(fc_parts), "-map", out_pad, "-an",
                                            *enc_step1, "-threads", "2", "-y", sp])
                    code, err = host._ffrun(cmd_one, timeout=600, job_id=job_id, cancel_ev=cancel_ev)
                    if is_cancelled():
                        return
                    if code != 0 or not os.path.isfile(sp):
                        fail(err or ("第 %d 路降采样失败" % (i + 1)))
                        return
                    small.append(sp)
                    setpct((i + 1) / float(n) * step1_cap)

            if is_cancelled():
                return

            setpct(step1_cap if n > 1 else 5, "正在编码输出 MP4…")
            cmd = [host.FFMPEG_BIN, "-hide_banner", "-loglevel", "error", "-y", "-filter_threads", "1"]
            fc = []
            if n == 1:
                vf_one = "scale=%d:%d,setsar=1,fps=%d" % (OW, OH, fps)
                in_args, fc_parts, last = build_trim_inputs(cam_segs[0], vf_one)
                cmd += in_args
                fc += fc_parts
            else:
                for f in small:
                    cmd += ["-i", f]
                for i in range(n):
                    fc.append("[%d:v]setsar=1[v%d]" % (i, i))
                cells = "|".join("%d_%d" % (pos[i][0], pos[i][1]) for i in range(n))
                fc.append("".join("[v%d]" % i for i in range(n)) +
                          "xstack=inputs=%d:layout=%s:fill=black[vg]" % (n, cells))
                last = "[vg]"
            if ass:
                sub = "subtitles='%s':fontsdir='%s'" % (ass.replace(":", "\\:").replace("'", ""),
                                                        host._font_dir().replace("'", ""))
                fc.append("%s%s[vout]" % (last, sub))
                last = "[vout]"
            if push_max_kbps is not None and push_max_kbps < 4000:
                enc_final = host.vpu_codec.sw_encode_args(codec, preset="veryfast", kbps=push_max_kbps, threads=2)
            else:
                enc_final = host.vpu_codec.sw_encode_args(codec, preset="veryfast", crf=25, threads=2)
            cmd += ["-filter_complex", ";".join(fc), "-map", last, "-an",
                    *enc_final, "-threads", "2", "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", out_path]
            base_pct = step1_cap if n > 1 else 5
            span_pct = max(1, enc_cap - base_pct)
            code, err = _run_progress_cmd(cmd, base_pct, span_pct)
            if is_cancelled():
                try:
                    if os.path.isfile(out_path):
                        os.unlink(out_path)
                except OSError:
                    pass
                return
            if not (code == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0):
                tail = [x for x in (err or "").strip().splitlines() if x.strip()]
                fail(tail[-1] if tail else ("ffmpeg 退出码 %d" % code))
                return

        out_size = os.path.getsize(out_path)
        done_msg = ""
        if push_info:
            conf = host.notify_conf()
            mb = out_size / 1048576.0
            setpct(86, "合成完成 (%.1f MB)，正在上传飞书…" % mb)
            if not host._dm_ready(conf):
                fail("飞书私聊未就绪：请在「设置 → 推送」配好 App ID/Secret 与接收人")
                return
            if mb > 29.5:
                with host.STITCH_LOCK:
                    job = host.STITCH_JOBS.get(job_id)
                    if job:
                        job["path"] = out_path
                        job["size"] = out_size
                fail("合成视频 %.1fMB 超过飞书 30MB 上限，请缩短时间段或降低清晰度（可点下方直接下载本地）" % mb)
                return

            def _on_upload_progress(sent_b, total_b, bps):
                if is_cancelled():
                    return
                tot = max(1, int(total_b or out_size or 1))
                frac = max(0.0, min(1.0, float(sent_b) / float(tot)))
                pct = 86 + int(round(frac * 12.0))
                spd = ""
                if bps >= 1048576.0:
                    spd = " (%.1f MB/s)" % (bps / 1048576.0)
                elif bps >= 1024.0:
                    spd = " (%.0f KB/s)" % (bps / 1024.0)
                setpct(min(98, pct), "正在上传飞书 %.1f/%.1f MB%s…" % (
                    sent_b / 1048576.0, max(0.1, tot / 1048576.0), spd
                ))

            try:
                dur_i = max(1, int(round(total or 30)))
                try:
                    fk = host._feishu_upload_file(
                        conf, out_path, dur_i,
                        on_progress=_on_upload_progress, cancel_ev=cancel_ev,
                    )
                except TypeError:
                    fk = host._feishu_upload_file(conf, out_path, dur_i)
                if is_cancelled():
                    return
                setpct(99, "上传完成，正在发送飞书消息…")
                host._feishu_send_media(conf, fk)
                try:
                    host._feishu_send_dm(conf, host._feishu_card(
                        conf, push_info["cat"], push_info["name"],
                        img_key=None, meta_override=meta, cam_count=n,
                    ))
                except Exception:
                    pass
                done_msg = "已推送 %.0f 秒视频 (%.1fMB) 到飞书私聊" % (max(1, round(total or 0)), mb)
            except Exception as ex:
                if is_cancelled():
                    return
                with host.STITCH_LOCK:
                    job = host.STITCH_JOBS.get(job_id)
                    if job:
                        job["path"] = out_path
                        job["size"] = out_size
                fail("飞书推送失败: %s" % str(ex)[:160])
                return

        with host.STITCH_LOCK:
            job = host.STITCH_JOBS.get(job_id)
            if job and job.get("state") != "cancelled":
                job["state"] = "done"
                job["pct"] = 100
                job["path"] = out_path
                job["size"] = out_size
                job["stage"] = "已完成"
                job["msg"] = done_msg
                job["done_at"] = time.time()
                host.diag_incr("export_ok")
                host.diag_log("INFO", "export", "export_done", job_id=job_id, q=q, size=out_size,
                              ms=int((time.monotonic() - _exp_t0) * 1000))
    except Exception as ex:
        fail(str(ex))
    finally:
        try:
            for f in os.listdir(tmpdir):
                os.unlink(os.path.join(tmpdir, f))
            os.rmdir(tmpdir)
        except OSError:
            pass


def start_export(host, cat, name, cams, wm=True, q="720p", files=None, segments=None,
                 ss=None, dur=None, push_feishu=False):
    """创建「服务端合成/裁剪/带水印/推飞书」任务, 返回 (job_id, 错误)。"""
    host._prune_export_jobs()
    if not os.path.isfile(host.FFMPEG_BIN):
        return None, "设备上没有 ffmpeg, 无法生成 mp4"
    if wm and not host._wm_font():
        return None, ("设备缺少中文字体, 水印烧不进去: 请先点「安装字体」(约 17MB) 再导出, "
                      "或取消勾选水印直接导出视频")
    if push_feishu and not host._dm_ready(host.notify_conf()):
        return None, "飞书私聊未就绪: 请先在「设置 → 推送」配置 App ID/Secret 和接收人"

    def _resolve_seg_files(s_cat, s_event, s_files, s_cams):
        if s_cat not in host.CATS or host.safe_name(s_event) != s_event or s_event in (".", ".."):
            return None, None, "事件不存在"
        evdir = host.safe_archive_dir(os.path.join(host.ARCHIVE, s_cat, s_event))
        avail_names = set()
        if evdir and os.path.isdir(evdir):
            for f in os.listdir(evdir):
                if f.lower().endswith(".mp4") and host.safe_name(f) == f:
                    avail_names.add(f)
        if s_cat in image_media.CATS:
            avail_names.update(host.IMAGE_INDEX.get_event_files(s_cat, s_event).keys())
        if not avail_names:
            return None, None, "事件不存在"
        if isinstance(s_files, list) and s_files:
            picked = []
            for f in s_files:
                b = host.safe_name(str(f))
                if not b or not b.lower().endswith(".mp4") or b not in avail_names:
                    continue
                if s_cams and host.cam_of(b) not in s_cams:
                    continue
                if b not in picked:
                    picked.append(b)
            chosen = host.order_files(picked) if picked else []
        else:
            chosen = host.latest_group(sorted(avail_names))
            if s_cams:
                chosen = [f for f in chosen if host.cam_of(f) in s_cams]
            chosen = host.order_files(chosen)
        if not chosen:
            return None, None, "没有可导出的片段"
        ev_meta = {}
        if evdir and os.path.isfile(os.path.join(evdir, "event.json")):
            try:
                with open(os.path.join(evdir, "event.json"), encoding="utf-8", errors="ignore") as jf:
                    ev_meta = json.load(jf) or {}
            except Exception:
                ev_meta = {}
        elif s_cat in image_media.CATS:
            ev_meta = host.IMAGE_INDEX.get_event_meta(s_cat, s_event) or {}
        return chosen, ev_meta, ""

    if isinstance(segments, list) and segments:
        if len(segments) > 3:
            return None, "单次最多拼接 3 个连续片段 (约 2 分钟以内)"
        raw_segs = segments
    else:
        raw_segs = [{"cat": cat, "event": name, "files": files, "ss": ss, "dur": dur}]

    meta = {}
    per_cam = {}
    total = 0.0
    first_cat, first_name = cat, name
    for idx, seg in enumerate(raw_segs):
        if not isinstance(seg, dict):
            return None, "片段参数错误"
        s_cat = str(seg.get("cat") or cat or "")
        s_ev = str(seg.get("event") or seg.get("name") or name or "")
        if idx == 0:
            first_cat, first_name = s_cat, s_ev
        chosen, ev_meta, err = _resolve_seg_files(s_cat, s_ev, seg.get("files"), cams)
        if err:
            return None, err
        if not meta and ev_meta:
            meta = ev_meta
        seg_paths = [(host.cam_of(f), host.resolve_media_source(s_cat, s_ev, f)) for f in chosen]
        if not all(p for _, p in seg_paths):
            return None, "片段已失效, 请刷新后重试"
        try:
            s_ss = max(0.0, float(seg.get("ss") or 0.0))
        except (TypeError, ValueError):
            s_ss = 0.0
        raw_dur = seg.get("dur")
        clip_len = host.probe_duration(seg_paths[0][1]) or 60.0
        if raw_dur is not None and raw_dur != "":
            try:
                s_dur = max(0.5, float(raw_dur))
            except (TypeError, ValueError):
                s_dur = max(1.0, clip_len - s_ss)
        else:
            s_dur = max(1.0, clip_len - s_ss)
        if clip_len > 0:
            s_ss = min(s_ss, max(0.0, clip_len - 0.5))
            s_dur = min(s_dur, max(0.5, clip_len - s_ss))
        total += s_dur
        for c_name, fp in seg_paths:
            per_cam.setdefault(c_name, []).append((fp, s_ss, s_dur))

    if total > host.EXPORT_MAX_DURATION:
        return None, "导出时长 %.0f 秒超过上限 (%d 秒), 请缩短时间范围" % (total, host.EXPORT_MAX_DURATION)
    cam_order = host.CAM_ORDER6 if len(per_cam) >= 6 else host.CAM_ORDER4
    ordered_cams = sorted(per_cam.keys(), key=lambda c: (cam_order.index(c) if c in cam_order else 99, c))
    cam_segs = [per_cam[c] for c in ordered_cams]
    if not cam_segs:
        return None, "没有可导出的片段"

    busy_message = "已有导出/合成任务在进行, 请等它完成或先取消"
    with host.STITCH_LOCK:
        if any(j.get("state") == "running" for j in host.STITCH_JOBS.values()):
            return None, busy_message
    avail = host.mem_available_mb()
    if 0 < avail < 300 and host._PREVIEW_LRU_BYTES[0] > 16 * 1024 * 1024:
        host._preview_lru_trim(max_bytes=16 * 1024 * 1024)
        avail = host.mem_available_mb()
    if 0 < avail < 260:
        return None, "设备可用内存不足(%dMB), 稍后再试" % avail
    os.makedirs(host.STITCH_DIR, exist_ok=True)
    now = time.time()
    for old in os.listdir(host.STITCH_DIR):
        p = os.path.join(host.STITCH_DIR, old)
        try:
            if os.path.isfile(p) and now - os.path.getmtime(p) > 3600:
                os.unlink(p)
        except OSError:
            pass
    job_id = "%s-ex%d" % (first_name.replace(":", "-"), int(now * 1000) % 1000000)
    out_path = os.path.join(host.STITCH_DIR, job_id + ".mp4")
    trimmed = bool(
        len(raw_segs) > 1 or ss or dur or any(
            (seg.get("ss") or 0) > 0.02 or (seg.get("dur") is not None and seg.get("dur") != "")
            for seg in raw_segs
        )
    )
    dur_tag = "_%ds" % int(round(total)) if trimmed else ""
    job = {
        "state": "running", "pct": 0, "path": None, "out_path": out_path, "size": 0,
        "name": "%s_%d路%s.mp4" % (first_name, len(cam_segs), dur_tag),
        "stage": "准备合成…", "msg": "", "push_feishu": bool(push_feishu),
        "started_at": now, "done_at": 0, "cancel": threading.Event(), "proc": None,
    }
    push_info = {"cat": first_cat, "name": first_name} if push_feishu else None
    worker_paths = [segs[0][0] for segs in cam_segs] if not trimmed else cam_segs
    return host._queue_stitch_job(job_id, job, host._export_worker,
                                  (worker_paths, out_path, total, bool(wm), q, meta, push_info), busy_message)


def queue_stitch_job(host, job_id, job, worker, args, busy_message):
    with host.STITCH_LOCK:
        if any(j.get("state") == "running" for j in host.STITCH_JOBS.values()):
            return None, busy_message
        host.STITCH_JOBS[job_id] = job
    try:
        threading.Thread(target=worker, args=(job_id, *args), daemon=True).start()
    except RuntimeError:
        with host.STITCH_LOCK:
            host.STITCH_JOBS.pop(job_id, None)
        return None, "合成任务启动失败"
    return job_id, None
