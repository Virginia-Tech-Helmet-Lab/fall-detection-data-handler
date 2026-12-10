import React, { useRef, useState, useEffect, useCallback } from 'react';
import { basePath } from '../../api/client';
import './VideoPlayer.css';

/*
 * Frame-accurate player.
 *
 * The server serves a proxy whose frame i is source frame i (cv2 decode order == pose frame_id),
 * encoded at constant fps starting at t=0, with frame i stamped in a bar under the picture
 * (text + 20-bit barcode). Seeks target the middle of a frame's display interval, and while
 * paused the frame index is read from the barcode of the frame actually presented, so the
 * index we report never depends on browser timestamp rounding.
 */

const BARCODE_BITS = 20;
const POLL_MS = 1500;

function readStamp(video, info, canvas) {
    const { proxy_width: w, height: contentH, bar_height: barH, barcode_cell: cell } = info;
    if (!video.videoWidth || video.videoWidth !== w) return null;
    canvas.width = w;
    canvas.height = barH;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    ctx.drawImage(video, 0, contentH, w, barH, 0, 0, w, barH);
    const yc = Math.floor(barH / 2);
    const r = Math.max(1, Math.floor(cell / 4));
    let value = 0;
    for (let k = 0; k < BARCODE_BITS; k++) {
        const xc = cell + k * cell + Math.floor(cell / 2);
        const px = ctx.getImageData(xc - r, yc - r, 2 * r + 1, 2 * r + 1).data;
        let sum = 0;
        for (let p = 0; p < px.length; p += 4) sum += (px[p] + px[p + 1] + px[p + 2]) / 3;
        value = (value << 1) | (sum / (px.length / 4) > 127 ? 1 : 0);
    }
    return value;
}

const VideoPlayer = ({ videoId, onPositionChange, onFrameInfo, renderOverlay, markers, seekRequest }) => {
    const videoRef = useRef(null);
    const wrapperRef = useRef(null);
    const stampCanvasRef = useRef(null);
    const targetFrameRef = useRef(0);

    const [info, setInfo] = useState(null);           // frame-info from server
    const [error, setError] = useState(null);
    const [isPlaying, setIsPlaying] = useState(false);
    const [frame, setFrame] = useState(0);
    const [stampMismatch, setStampMismatch] = useState(null);
    const [playbackRate, setPlaybackRate] = useState(1);
    const [zoom, setZoom] = useState(1);
    const [isDragging, setIsDragging] = useState(false);
    const [panPosition, setPanPosition] = useState({ x: 0, y: 0 });
    const [lastMousePosition, setLastMousePosition] = useState({ x: 0, y: 0 });
    const [gotoValue, setGotoValue] = useState('');
    const [pictureStarts, setPictureStarts] = useState(null);   // frames where a new picture begins

    const fps = info?.fps || 0;
    const nFrames = info?.n_frames || 0;
    const ready = info?.status === 'ready';

    // ---- Load frame info (polls while the proxy is being built) ----
    useEffect(() => {
        let cancelled = false;
        let timer = null;
        setInfo(null);
        setError(null);
        setFrame(0);
        setIsPlaying(false);
        setStampMismatch(null);
        setZoom(1);
        setPanPosition({ x: 0, y: 0 });
        targetFrameRef.current = 0;

        const poll = async () => {
            try {
                const res = await fetch(`${basePath}/api/videos/${videoId}/frame-info`);
                const data = await res.json();
                if (cancelled) return;
                if (!res.ok) {
                    setError(data.detail || `Frame info failed (${res.status})`);
                } else if (data.status === 'building') {
                    setInfo(data);
                    timer = setTimeout(poll, POLL_MS);
                } else if (data.status === 'error') {
                    setError(`Could not build frame-accurate proxy: ${data.error}`);
                } else {
                    setInfo(data);
                    onFrameInfo && onFrameInfo(data);
                }
            } catch (e) {
                if (!cancelled) setError(`Frame info request failed: ${e.message}`);
            }
        };
        poll();
        return () => { cancelled = true; clearTimeout(timer); };
    }, [videoId]);

    useEffect(() => {
        if (!ready) return;
        let cancelled = false, timer = null;
        setPictureStarts(null);
        const poll = async () => {
            try {
                const r = await fetch(`${basePath}/api/videos/${videoId}/pictures`);
                const d = await r.json();
                if (cancelled) return;
                if (d.status === 'ready') setPictureStarts(d.starts);
                else if (d.status === 'building') timer = setTimeout(poll, 2000);
            } catch (e) { /* navigation by picture is optional */ }
        };
        poll();
        return () => { cancelled = true; clearTimeout(timer); };
    }, [ready, videoId]);

    // First frame of the picture shown at frame f (binary search).
    const pictureStartOf = useCallback((f) => {
        if (!pictureStarts || !pictureStarts.length) return f;
        let lo = 0, hi = pictureStarts.length - 1, best = 0;
        while (lo <= hi) {
            const mid = (lo + hi) >> 1;
            if (pictureStarts[mid] <= f) { best = pictureStarts[mid]; lo = mid + 1; } else hi = mid - 1;
        }
        return best;
    }, [pictureStarts]);

    const report = useCallback((f) => {
        targetFrameRef.current = f;
        setFrame(f);
        const paused = videoRef.current ? videoRef.current.paused : true;
        if (onPositionChange && fps) onPositionChange(f / fps, f, fps, nFrames / fps, nFrames, paused);
    }, [onPositionChange, fps, nFrames]);

    const frameFromTime = useCallback((t) => {
        return Math.min(Math.max(Math.floor(t * fps + 1e-3), 0), Math.max(nFrames - 1, 0));
    }, [fps, nFrames]);

    // Called whenever a frame is presented. While paused, trust the stamp over the clock.
    const onPresented = useCallback((mediaTime) => {
        const video = videoRef.current;
        if (!video || !ready) return;
        // Chrome reports the presented frame's start time (i/fps); Firefox reports the seek target
        // ((i+0.5)/fps). floor(t*fps + eps) gives i for both; Math.round would give i+1 on Firefox.
        const computed = frameFromTime(mediaTime != null ? mediaTime : video.currentTime);
        if (!video.paused) {
            report(computed);
            return;
        }
        // A newer seek is still in flight: this frame is stale. Don't let it overwrite the
        // step target (rapid key presses would lose steps); 'seeked' re-verifies at the end.
        if (video.seeking) return;
        let stamped = null;
        try {
            stamped = readStamp(video, info, stampCanvasRef.current);
        } catch (e) {
            stamped = null;  // canvas unavailable; fall back to the clock
        }
        if (stamped != null && stamped < nFrames) {
            setStampMismatch(stamped !== computed ? { stamped, computed } : null);
            report(stamped);
        } else {
            report(computed);
        }
    }, [ready, fps, nFrames, info, frameFromTime, report]);

    // requestVideoFrameCallback gives the exact presentation time of each displayed frame.
    useEffect(() => {
        const video = videoRef.current;
        if (!video || !ready || !('requestVideoFrameCallback' in HTMLVideoElement.prototype)) return;
        let handle;
        const cb = (_now, md) => {
            onPresented(md.mediaTime);
            handle = video.requestVideoFrameCallback(cb);
        };
        handle = video.requestVideoFrameCallback(cb);
        return () => video.cancelVideoFrameCallback(handle);
    }, [ready, onPresented]);

    const hasRVFC = typeof HTMLVideoElement !== 'undefined' && 'requestVideoFrameCallback' in HTMLVideoElement.prototype;

    const goToFrame = useCallback((f) => {
        const video = videoRef.current;
        if (!video || !ready) return;
        const target = Math.min(Math.max(Math.round(f), 0), nFrames - 1);
        if (!video.paused) video.pause();
        targetFrameRef.current = target;
        video.currentTime = (target + 0.5) / fps;   // middle of the frame's display interval
        report(target);
    }, [ready, nFrames, fps, report]);

    const step = useCallback((delta) => goToFrame(targetFrameRef.current + delta), [goToFrame]);

    // Jump to the previous / next frame where a new picture begins (skips repeated pictures).
    const stepPicture = useCallback((dir) => {
        const f = targetFrameRef.current;
        if (!pictureStarts || !pictureStarts.length) return step(dir);
        if (dir > 0) {
            const nxt = pictureStarts.find(s => s > f);
            goToFrame(nxt !== undefined ? nxt : nFrames - 1);
        } else {
            const cur = pictureStartOf(f);
            const target = cur < f ? cur : [...pictureStarts].reverse().find(s => s < f);
            goToFrame(target !== undefined ? target : 0);
        }
    }, [pictureStarts, pictureStartOf, goToFrame, step, nFrames]);

    // External seek requests (e.g. clicking a contact in the side panel)
    useEffect(() => {
        if (seekRequest && ready) goToFrame(seekRequest.frame);
    }, [seekRequest?.nonce]);

    const togglePlay = useCallback(() => {
        const video = videoRef.current;
        if (!video || !ready) return;
        if (video.paused) video.play(); else video.pause();
    }, [ready]);

    const handlePause = () => {
        setIsPlaying(false);
        // Snap to the middle of the frame on screen so the paused state is unambiguous.
        goToFrame(frameFromTime(videoRef.current.currentTime));
    };

    // ---- Keyboard: Space, ←/→ (±1), ↑/↓ (±10), ,/. (±1), Home/End. Shift+←/→ is left to the parent. ----
    useEffect(() => {
        const onKey = (e) => {
            const tag = e.target.tagName;
            if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || !ready) return;
            if (e.shiftKey && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) return;
            const actions = {
                ' ': togglePlay,
                ArrowLeft: () => step(-1), ArrowRight: () => step(1),
                ',': () => step(-1), '.': () => step(1),
                ArrowUp: () => step(10), ArrowDown: () => step(-10),
                '[': () => stepPicture(-1), ']': () => stepPicture(1),
                Home: () => goToFrame(0), End: () => goToFrame(nFrames - 1),
            };
            const action = actions[e.key];
            if (action) {
                e.preventDefault();
                action();
            }
        };
        window.addEventListener('keydown', onKey);
        return () => window.removeEventListener('keydown', onKey);
    }, [ready, togglePlay, step, stepPicture, goToFrame, nFrames]);

    // ---- Pan / zoom (unchanged behaviour) ----
    const handleMouseDown = (e) => {
        if (zoom > 1) {
            setIsDragging(true);
            setLastMousePosition({ x: e.clientX, y: e.clientY });
            document.body.style.cursor = 'grabbing';
        }
    };
    const handleMouseMove = (e) => {
        if (isDragging && zoom > 1) {
            const deltaX = e.clientX - lastMousePosition.x;
            const deltaY = e.clientY - lastMousePosition.y;
            const contentWidth = videoRef.current?.offsetWidth || 0;
            const contentHeight = videoRef.current?.offsetHeight || 0;
            const maxPanX = (zoom - 1) * contentWidth / 2;
            const maxPanY = (zoom - 1) * contentHeight / 2;
            setPanPosition({
                x: Math.max(-maxPanX, Math.min(maxPanX, panPosition.x + deltaX)),
                y: Math.max(-maxPanY, Math.min(maxPanY, panPosition.y + deltaY)),
            });
            setLastMousePosition({ x: e.clientX, y: e.clientY });
        }
    };
    const endDrag = () => {
        if (isDragging) {
            setIsDragging(false);
            document.body.style.cursor = '';
        }
    };
    useEffect(() => () => { document.body.style.cursor = ''; }, []);

    const handleZoomChange = (e) => {
        const newZoom = parseFloat(e.target.value);
        setZoom(newZoom);
        if (newZoom <= 1) setPanPosition({ x: 0, y: 0 });
    };

    const handlePlaybackRateChange = (e) => {
        const rate = parseFloat(e.target.value);
        setPlaybackRate(rate);
        if (videoRef.current) videoRef.current.playbackRate = rate;
    };

    const submitGoto = (e) => {
        e.preventDefault();
        const f = parseInt(gotoValue, 10);
        if (!Number.isNaN(f)) goToFrame(f);
        setGotoValue('');
        e.target.querySelector('input')?.blur();
    };

    if (error) {
        return <div className="video-player-container"><div className="error-message">{error}</div></div>;
    }
    if (!ready) {
        return (
            <div className="video-player-container">
                <div className="proxy-building">
                    Preparing frame-accurate video{info?.status === 'building' ? ' (first open of this video; this can take a minute)' : ''}…
                </div>
            </div>
        );
    }

    const time = frame / fps;
    return (
        <div className="video-player-container" style={{ position: 'relative' }} ref={wrapperRef}>
            <div style={{ position: 'relative', display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
                <div className="video-info">
                    <span className="time-display">
                        Frame <strong>{frame}</strong> / {nFrames - 1} · {time.toFixed(3)} s · {Number.isInteger(fps) ? fps : fps.toFixed(3)} fps
                        {pictureStarts && pictureStartOf(frame) !== frame && frame - pictureStartOf(frame) <= Math.max(1, Math.round(fps / 2)) && (
                            <span className="repeat-indicator" title="This frame repeats an earlier picture; contacts snap to the picture's first frame">
                                {' '}· same picture since frame {pictureStartOf(frame)}
                            </span>
                        )}
                        {info.possible_vfr && <span className="vfr-warning" title="Container reports different nominal and average frame rates. Frame indices are exact; times are nominal."> · possible VFR</span>}
                    </span>
                </div>
                {stampMismatch && (
                    <div className="stamp-mismatch">
                        Browser clock says frame {stampMismatch.computed}, stamped frame is {stampMismatch.stamped}. Using the stamped frame. Please report this.
                    </div>
                )}
                <div
                    className={`video-wrapper ${zoom > 1 ? 'zoomable' : ''} ${isDragging ? 'dragging' : ''}`}
                    style={{ cursor: zoom > 1 ? 'grab' : 'default' }}
                    onMouseDown={handleMouseDown}
                    onMouseMove={handleMouseMove}
                    onMouseUp={endDrag}
                    onMouseLeave={endDrag}
                >
                    <div className="video-zoom-container">
                        <div
                            className="video-content"
                            style={{
                                position: 'relative',
                                transform: `scale(${zoom})`,
                                transformOrigin: 'center center',
                                marginTop: `${zoom > 1 ? panPosition.y : 0}px`,
                                marginLeft: `${zoom > 1 ? panPosition.x : 0}px`,
                            }}
                        >
                            <video
                                ref={videoRef}
                                src={`${basePath}/api/video-file/${videoId}`}
                                className="video-element"
                                controls={false}
                                preload="auto"
                                onLoadedMetadata={() => {
                                    videoRef.current.playbackRate = playbackRate;
                                    goToFrame(0);
                                    setTimeout(() => window.dispatchEvent(new Event('videodimensionsupdate')), 200);
                                }}
                                onPlay={() => { setIsPlaying(true); report(targetFrameRef.current); }}
                                onPause={handlePause}
                                onSeeked={() => onPresented(null)}
                                onTimeUpdate={() => { if (!hasRVFC && !videoRef.current.paused) onPresented(null); }}
                                onError={() => setError('Failed to load video proxy.')}
                            />
                            {renderOverlay && renderOverlay({ videoRef, info, frame, paused: !isPlaying })}
                        </div>
                    </div>

                    <div className="controls-container">
                        <div className="custom-controls">
                            <button className="play-pause-btn" onClick={togglePlay} title="Play / pause (Space)">
                                {isPlaying ? '⏸' : '▶️'}
                            </button>
                            <button className="frame-step-btn" onClick={() => stepPicture(-1)} title="Previous new picture ([)">«</button>
                            <button className="frame-step-btn" onClick={() => step(-1)} title="Previous frame (←)">‹</button>
                            <button className="frame-step-btn" onClick={() => step(1)} title="Next frame (→)">›</button>
                            <button className="frame-step-btn" onClick={() => stepPicture(1)} title="Next new picture (])">»</button>
                            <div
                                className="progress-container"
                                onClick={(e) => {
                                    const rect = e.currentTarget.getBoundingClientRect();
                                    goToFrame(((e.clientX - rect.left) / rect.width) * (nFrames - 1));
                                }}
                            >
                                {(markers?.ranges || []).map((m, i) => (
                                    <div key={`r${i}`} className={`timeline-range ${m.active ? 'active' : ''}`}
                                         style={{ left: `${(m.start / Math.max(nFrames - 1, 1)) * 100}%`,
                                                  width: `${Math.max(((m.end - m.start) / Math.max(nFrames - 1, 1)) * 100, 0.4)}%` }} />
                                ))}
                                <div className="progress-bar" style={{ width: `${(frame / Math.max(nFrames - 1, 1)) * 100}%` }}></div>
                                {(markers?.ticks || []).map((t, i) => (
                                    <div key={`t${i}`} className="timeline-tick" style={{ left: `${(t / Math.max(nFrames - 1, 1)) * 100}%` }} />
                                ))}
                            </div>
                            <form className="goto-frame" onSubmit={submitGoto}>
                                <input
                                    type="number"
                                    min="0"
                                    max={nFrames - 1}
                                    placeholder="go to frame"
                                    value={gotoValue}
                                    onChange={(e) => setGotoValue(e.target.value)}
                                />
                            </form>
                        </div>
                    </div>
                </div>

                <div className="control-panel">
                    <div className="slider-control">
                        <label>Speed:</label>
                        <select value={playbackRate} onChange={handlePlaybackRateChange}>
                            {[0.1, 0.25, 0.5, 1, 2].map(r => <option key={r} value={r}>{r}x</option>)}
                        </select>
                    </div>
                    <div className="slider-control">
                        <label>
                            Zoom:
                            <span className="zoom-value">{zoom.toFixed(1)}x</span>
                        </label>
                        <input type="range" min="0.5" max="3" step="0.1" value={zoom} onChange={handleZoomChange} />
                    </div>
                </div>

                <canvas ref={stampCanvasRef} style={{ display: 'none' }} />
            </div>
        </div>
    );
};

export default VideoPlayer;
