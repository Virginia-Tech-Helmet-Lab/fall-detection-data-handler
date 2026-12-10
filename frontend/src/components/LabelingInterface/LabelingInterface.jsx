import React, { useState, useEffect, useRef, useCallback } from 'react';
import { basePath } from '../../api/client';
import apiClient from '../../api/client';
import VideoList from './VideoList';
import VideoPlayer from './VideoPlayer';
import BoundingBoxTool from './BoundingBoxTool';
import AnnotationPanel from './AnnotationPanel';
import FallPanel from './FallPanel';
import './LabelingInterface.css';
import { useProject } from '../../contexts/ProjectContext';

const LabelingInterface = () => {
    const { currentProject } = useProject();
    const [selectedVideo, setSelectedVideo] = useState(null);
    const [boundingBoxes, setBoundingBoxes] = useState([]);
    const [temporalAnnotations, setTemporalAnnotations] = useState([]);
    const [currentTime, setCurrentTime] = useState(0);
    const [currentFrame, setCurrentFrame] = useState(0);
    const [frameRate, setFrameRate] = useState(0);
    const [nFrames, setNFrames] = useState(0);
    const [isPaused, setIsPaused] = useState(true);
    const [listRefresh, setListRefresh] = useState(0);
    const [seekRequest, setSeekRequest] = useState(null);
    const [toast, setToast] = useState(null);
    const notify = useCallback((msg) => {
        setToast(msg);
        clearTimeout(window.__labelToastTimer);
        window.__labelToastTimer = setTimeout(() => setToast(null), 6000);
    }, []);
    const seekTo = useCallback((frame) => setSeekRequest({ frame, nonce: Date.now() + Math.random() }), []);
    const [duration, setDuration] = useState(0);
    // Blind mode hides other annotators' labels so reliability labels are independent.
    const [blindMode, setBlindMode] = useState(true);
    const [boundingBoxActive, setBoundingBoxActive] = useState(false);
    const [selectedLabel, setSelectedLabel] = useState('');
    const [viewerOpen, setViewerOpen] = useState(false);
    const annotationPanelRef = useRef();
    const videoContainerRef = useRef(null);

    // Video list for navigation
    const [videos, setVideos] = useState([]);
    const [currentVideoIndex, setCurrentVideoIndex] = useState(-1);

    // Fetch video list
    useEffect(() => {
        const fetchVideos = async () => {
            try {
                const params = new URLSearchParams();
                if (currentProject?.project_id) params.append('project_id', currentProject.project_id);
                params.append('per_page', '10000');
                const response = await apiClient.get(`/api/videos?${params}`);
                setVideos(response.data.videos || []);
            } catch (err) {
                console.error('Error fetching videos:', err);
            }
        };
        fetchVideos();
    }, [currentProject?.project_id]);

    // Track current index when video changes
    useEffect(() => {
        if (selectedVideo && videos.length > 0) {
            const idx = videos.findIndex(v => v.video_id === selectedVideo.video_id);
            setCurrentVideoIndex(idx);
        }
    }, [selectedVideo, videos]);

    const handleVideoSelect = (video) => {
        setSelectedVideo(video);
        setBoundingBoxes([]);
        setTemporalAnnotations([]);
        setBoundingBoxActive(false);
        setSelectedLabel('');
        setFrameRate(0);
        setNFrames(0);
        if (video && video.video_id) {
            fetchTemporalAnnotations(video.video_id);
            fetchBboxAnnotations(video.video_id);
        }
    };

    const goToPrevVideo = useCallback(() => {
        if (currentVideoIndex > 0) {
            handleVideoSelect(videos[currentVideoIndex - 1]);
        }
    }, [currentVideoIndex, videos]);

    const goToNextVideo = useCallback(() => {
        if (currentVideoIndex < videos.length - 1) {
            handleVideoSelect(videos[currentVideoIndex + 1]);
        }
    }, [currentVideoIndex, videos]);

    const toggleDone = async () => {
        if (!selectedVideo) return;
        const done = !!selectedVideo.is_completed;
        if (!done && fallMode) {
            const me = (localStorage.getItem('annotator_name') || '').trim();
            const mine = temporalAnnotations.filter(a => (a.annotator_name || '') === me);
            const falls = mine.filter(a => a.label === 'Fall');
            const blockers = [];
            if (!me) blockers.push('Enter your annotator name.');
            if (falls.some(f => f.end_frame == null)) blockers.push('A fall is still open: end it (frame where the body comes to rest).');
            falls.forEach((f, i) => {
                if (!mine.some(a => a.fall_id === f.annotation_id))
                    blockers.push(`Fall ${i + 1} (${f.start_frame}-${f.end_frame ?? 'open'}) has no contacts: label them, or end it again to mark "contacts not visible".`);
            });
            const orphans = mine.filter(a => a.frame_index != null && contactLabels.includes(a.label) && a.fall_id == null);
            if (orphans.length) blockers.push(`${orphans.length} contact(s) not attached to a fall: ` +
                orphans.map(a => `${a.label}@${a.frame_index}`).join(', ') + ' (delete and redo inside a fall).');
            if (!falls.length && !mine.some(a => a.label === 'EXCLUDE_no_fall'))
                blockers.push('No falls labeled. Start a fall, or press "No fall in this video".');
            const orphanBoxes = boundingBoxes.filter(b => !b.temporal_annotation_id);
            if (orphanBoxes.length) blockers.push(`${orphanBoxes.length} box(es) without a contact label (delete them).`);
            if (blockers.length) {
                alert('Not done yet:\n\n' + blockers.map(b => '• ' + b).join('\n'));
                return;
            }
            const dups = falls.flatMap((f, i) => {
                const parts = mine.filter(a => a.fall_id === f.annotation_id && contactLabels.includes(a.label)).map(a => a.label);
                return [...new Set(parts.filter((p, j) => parts.indexOf(p) !== j))].map(p => `Fall ${i + 1}: ${p}`);
            });
            if (dups.length && !window.confirm(`Same body part labeled more than once:\n${dups.join('\n')}\n\nMark done anyway?`)) return;
        } else if (!done) {
            const linked = new Set(boundingBoxes.map(b => b.temporal_annotation_id).filter(Boolean));
            const boxlessContacts = temporalAnnotations.filter(a =>
                a.frame_index != null && contactLabels.includes(a.label) && !linked.has(a.annotation_id));
            const orphanBoxes = boundingBoxes.filter(b => !b.temporal_annotation_id);
            const problems = [];
            if (temporalAnnotations.length === 0 && boundingBoxes.length === 0) problems.push('This video has no labels at all.');
            if (pairedMode && orphanBoxes.length) problems.push(`${orphanBoxes.length} box(es) without a contact label: ` +
                orphanBoxes.map(b => `${b.part_label}@${b.frame_index}`).join(', ') + ' (delete and redo them as contacts).');
            if (boxlessContacts.length) problems.push(`${boxlessContacts.length} contact(s) without a box: ` +
                boxlessContacts.map(a => `${a.label}@${a.frame_index}`).join(', ') + ' (OK only if the body part is not visible).');
            if (pairedMode && temporalAnnotations.length > 0 && !temporalAnnotations.some(a => a.label === 'Fall' || a.label.startsWith('EXCLUDE')))
                problems.push('No Fall range (or EXCLUDE label) yet.');
            if (problems.length && !window.confirm(problems.join('\n\n') + '\n\nMark done anyway?')) return;
        }
        try {
            await apiClient.post(`/api/videos/${selectedVideo.video_id}/${done ? 'reopen' : 'complete'}`);
            const updated = { ...selectedVideo, is_completed: !done, status: done ? 'pending' : 'completed' };
            setSelectedVideo(updated);
            setVideos(prev => prev.map(v => (v.video_id === updated.video_id ? updated : v)));
            setListRefresh(k => k + 1);
        } catch (err) {
            alert(`Could not update video status: ${err.response?.data?.detail || err.message}`);
        }
    };

    const handleBoxesUpdate = (boxes) => {
        if (selectedVideo) fetchBboxAnnotations(selectedVideo.video_id);
    };

    const handlePositionChange = useCallback((time, frame, rate, totalDuration, totalFrames, paused) => {
        setIsPaused(paused);
        setCurrentTime(time);
        setCurrentFrame(frame);
        setFrameRate(rate);
        setDuration(totalDuration);
        setNFrames(totalFrames);
    }, []);

    const annotatorName = (localStorage.getItem('annotator_name') || '').trim();
    const visibleTemporal = blindMode && annotatorName
        ? temporalAnnotations.filter(a => (a.annotator_name || '').trim() === annotatorName)
        : temporalAnnotations;
    const hiddenCount = temporalAnnotations.length - visibleTemporal.length;

    const handleBoundingBoxActivate = (isActive, label) => {
        setBoundingBoxActive(isActive);
        setSelectedLabel(label);
    };

    const fetchTemporalAnnotations = async (videoId) => {
        try {
            const response = await fetch(`${basePath}/api/annotations/${videoId}`);
            if (response.ok) {
                const data = await response.json();
                setTemporalAnnotations(data);
            }
        } catch (error) {
            console.error('Error fetching temporal annotations:', error);
            setTemporalAnnotations([]);
        }
    };

    const fetchBboxAnnotations = async (videoId) => {
        try {
            const response = await fetch(`${basePath}/api/bbox-annotations/${videoId}`);
            if (response.ok) {
                const data = await response.json();
                setBoundingBoxes(data);
            }
        } catch (error) {
            console.error('Error fetching bbox annotations:', error);
            setBoundingBoxes([]);
        }
    };

    const handleDeleteAnnotation = async (annotationId) => {
        if (!window.confirm('Delete this annotation?')) return;
        try {
            const response = await fetch(`${basePath}/api/annotations/${annotationId}`, { method: 'DELETE' });
            if (response.ok && selectedVideo) {
                fetchTemporalAnnotations(selectedVideo.video_id);
                fetchBboxAnnotations(selectedVideo.video_id);      // its box goes with it
            }
        } catch (error) {
            console.error('Error deleting annotation:', error);
        }
    };

    const deleteBboxById = async (bboxId) => {
        try {
            const response = await fetch(`${basePath}/api/bbox-annotations/${bboxId}`, { method: 'DELETE' });
            if (response.ok) {
                setBoundingBoxes(prev => prev.filter(b => b.bbox_id !== bboxId));
                fetchTemporalAnnotations(selectedVideo.video_id);   // a contact's label goes with its box
            } else alert(`Could not delete box: ${(await response.json()).detail}`);
        } catch (error) {
            console.error('Error deleting bbox:', error);
        }
    };

    const handleDeleteBbox = async (bboxId) => {
        if (!window.confirm('Delete this bounding box?')) return;
        await deleteBboxById(bboxId);
    };

    const schema = currentProject?.annotation_schema || {};
    const contactLabels = (schema.body_parts || []).filter(p => (schema.event_types || []).includes(p));
    const pairedMode = contactLabels.length > 0 && contactLabels.length === (schema.body_parts || []).length;
    const fallMode = pairedMode && (schema.event_types || []).includes('Fall');

    const handleSaveBbox = async (box) => {
        const annotator = (localStorage.getItem('annotator_name') || '').trim();
        if (!annotator) {
            alert('Enter your annotator name first');
            return;
        }
        try {
            let response;
            if (pairedMode) {
                // Contact = single-frame label + box, saved atomically
                const meta = annotationPanelRef.current?.getContactMeta?.() || {};
                response = await fetch(`${basePath}/api/contacts`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        video_id: selectedVideo.video_id, frame_index: box.frame_index, label: box.part_label,
                        x: box.x, y: box.y, width: box.width, height: box.height,
                        annotator_name: annotator, confidence: meta.confidence || 'certain', notes: meta.notes || null,
                        fall_id: meta.fall_id ?? null,
                    }),
                });
            } else {
                response = await fetch(`${basePath}/api/bbox-annotations`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ ...box, video_id: selectedVideo.video_id, annotator_name: annotator,
                                           coordinate_space: 'source_pixels' }),
                });
            }
            const data = await response.json();
            if (!response.ok) {
                alert(`Not saved: ${data.detail || response.status}`);
                return;
            }
            fetchBboxAnnotations(selectedVideo.video_id);
            fetchTemporalAnnotations(selectedVideo.video_id);
            setBoundingBoxActive(false);   // one box per contact; avoid accidental extra boxes
            setSelectedLabel('');
            if (pairedMode) annotationPanelRef.current?.contactSaved?.();
            const saved = data.annotation;
            if (saved && saved.snapped_from != null) {
                notify(`Saved at frame ${saved.frame_index}, the first frame of that picture (you were on ${saved.snapped_from}, which repeats it).`);
                seekTo(saved.frame_index);
            }
        } catch (error) {
            alert(`Not saved: ${error.message}`);
        }
    };

    // Keyboard shortcuts
    useEffect(() => {
        const handleKeydown = (event) => {
            if (event.target.tagName === 'INPUT' || event.target.tagName === 'TEXTAREA' || event.target.tagName === 'SELECT') {
                return;
            }

            switch (event.key) {
                case 'ArrowLeft':
                    if (event.shiftKey) {
                        event.preventDefault();
                        goToPrevVideo();
                    }
                    break;
                case 'ArrowRight':
                    if (event.shiftKey) {
                        event.preventDefault();
                        goToNextVideo();
                    }
                    break;
                case 'b':
                case 'B':
                    // Only toggle when a body part is selected; never draw boxes with an empty/implicit label.
                    if (boundingBoxActive || selectedLabel) {
                        event.preventDefault();
                        handleBoundingBoxActivate(!boundingBoxActive, selectedLabel);
                    }
                    break;
                default:
                    break;
            }
        };

        window.addEventListener('keydown', handleKeydown);
        return () => window.removeEventListener('keydown', handleKeydown);
    }, [goToPrevVideo, goToNextVideo, boundingBoxActive, selectedLabel]);

    return (
        <div className="labeling-layout">
            {toast && <div className="label-toast" onClick={() => setToast(null)}>{toast}</div>}
            <div className="labeling-container">
                <div className="video-list-panel">
                    <VideoList
                        onVideoSelect={handleVideoSelect}
                        projectId={currentProject?.project_id}
                        refreshKey={listRefresh}
                    />
                </div>
                <div className="video-display-panel">
                    {/* Video Navigation Bar */}
                    {selectedVideo && videos.length > 0 && (
                        <div className="video-nav-bar">
                            <button
                                className="nav-btn"
                                onClick={goToPrevVideo}
                                disabled={currentVideoIndex <= 0}
                                title="Previous video (Shift+Left)"
                            >
                                &larr; Prev
                            </button>
                            <span className="nav-counter">
                                Video {currentVideoIndex + 1} / {videos.length} · {selectedVideo.filename}
                            </span>
                            <button
                                className={`nav-btn done-btn ${selectedVideo.is_completed ? 'is-done' : ''}`}
                                onClick={toggleDone}
                                title="Mark this video as fully reviewed (all contacts, Fall ranges or an EXCLUDE label entered)"
                            >
                                {selectedVideo.is_completed ? '✓ Done (reopen)' : 'Mark done'}
                            </button>
                            <button
                                className="nav-btn"
                                onClick={goToNextVideo}
                                disabled={currentVideoIndex >= videos.length - 1}
                                title="Next video (Shift+Right)"
                            >
                                Next &rarr;
                            </button>
                        </div>
                    )}

                    {selectedVideo ? (
                        <div className="video-player-wrapper" ref={videoContainerRef}>
                            <VideoPlayer
                                videoId={selectedVideo.video_id}
                                onPositionChange={handlePositionChange}
                                seekRequest={seekRequest}
                                markers={{
                                    ranges: temporalAnnotations.filter(a => a.label === 'Fall' && a.start_frame != null)
                                        .map(a => ({ start: a.start_frame, end: a.end_frame ?? a.start_frame })),
                                    ticks: temporalAnnotations.filter(a => a.frame_index != null && contactLabels.includes(a.label))
                                        .map(a => a.frame_index),
                                }}
                                renderOverlay={({ videoRef, info, frame, paused }) => (
                                    <BoundingBoxTool
                                        videoRef={videoRef}
                                        info={info}
                                        currentFrame={frame}
                                        paused={paused}
                                        boxes={boundingBoxes}
                                        isActive={boundingBoxActive}
                                        selectedLabel={selectedLabel}
                                        onSave={handleSaveBbox}
                                        onDelete={deleteBboxById}
                                        paired={pairedMode}
                                    />
                                )}
                            />
                            {/* Hotkey Footer */}
                            <div className="hotkey-footer">
                                <div className="hotkey-group">
                                    <kbd>Space</kbd> <span>Play / Pause</span>
                                </div>
                                <div className="hotkey-group">
                                    <kbd>&larr;</kbd> <kbd>&rarr;</kbd> <span>&plusmn;1 frame</span>
                                </div>
                                <div className="hotkey-group">
                                    <kbd>&uarr;</kbd> <kbd>&darr;</kbd> <span>&plusmn;10 frames</span>
                                </div>
                                <div className="hotkey-group">
                                    <kbd>Shift</kbd>+<kbd>&larr;</kbd> <kbd>&rarr;</kbd> <span>Prev / Next video</span>
                                </div>
                                <div className="hotkey-group">
                                    <kbd>B</kbd> <span>Bbox mode</span>
                                </div>
                            </div>
                        </div>
                    ) : (
                        <p className="select-prompt">Select a video from the list to begin annotating.</p>
                    )}
                </div>
                <div className="annotation-panel-container">
                    {selectedVideo && fallMode ? (
                        <FallPanel
                            ref={annotationPanelRef}
                            videoId={selectedVideo.video_id}
                            currentFrame={currentFrame}
                            frameRate={frameRate}
                            nFrames={nFrames}
                            isPaused={isPaused}
                            temporalAnnotations={temporalAnnotations}
                            boundingBoxes={boundingBoxes}
                            bodyParts={schema.body_parts || []}
                            armedLabel={boundingBoxActive ? selectedLabel : ''}
                            onArm={(label) => handleBoundingBoxActivate(true, label)}
                            onDisarm={() => handleBoundingBoxActivate(false, '')}
                            onChanged={async () => {
                                await fetchTemporalAnnotations(selectedVideo.video_id);
                                await fetchBboxAnnotations(selectedVideo.video_id);
                            }}
                            onSeek={seekTo}
                            notify={notify}
                            videoNotes={selectedVideo.notes}
                            videoFlagged={selectedVideo.flagged}
                            onSaveVideoMeta={async (patch) => {
                                const r = await fetch(`${basePath}/api/videos/${selectedVideo.video_id}/meta`, {
                                    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch),
                                });
                                if (!r.ok) throw new Error((await r.json()).detail || r.status);
                                const d = await r.json();
                                const updated = { ...selectedVideo, notes: d.notes, flagged: d.flagged };
                                setSelectedVideo(updated);
                                setVideos(prev => prev.map(v => (v.video_id === updated.video_id ? updated : v)));
                                setListRefresh(k => k + 1);
                            }}
                        />
                    ) : selectedVideo ? (
                        <AnnotationPanel
                            ref={annotationPanelRef}
                            videoId={selectedVideo.video_id}
                            currentFrame={currentFrame}
                            currentTime={currentTime}
                            frameRate={frameRate}
                            nFrames={nFrames}
                            isPaused={isPaused}
                            duration={duration}
                            onAnnotationSaved={() => fetchTemporalAnnotations(selectedVideo.video_id)}
                            notify={notify}
                            onSeek={seekTo}
                            onBoundingBoxActivate={handleBoundingBoxActivate}
                            isBoundingBoxActive={boundingBoxActive}
                        />
                    ) : (
                        <p>No video selected.</p>
                    )}
                </div>

                {/* Annotations Viewer Toggle Tab */}
                <div
                    className={`viewer-tab ${viewerOpen ? 'open' : ''}`}
                    onClick={() => setViewerOpen(!viewerOpen)}
                    title={viewerOpen ? 'Hide annotations' : 'Show annotations'}
                >
                    <span className="viewer-tab-label">Annotations</span>
                    <span className="viewer-tab-caret">{viewerOpen ? '\u203A' : '\u2039'}</span>
                </div>

                {/* Collapsible Annotations Viewer */}
                {viewerOpen && (
                    <div className="annotations-viewer">
                        <div className="viewer-header">
                            <h3>Annotations</h3>
                            <span className="viewer-counts">
                                {visibleTemporal.length + boundingBoxes.length} shown
                            </span>
                        </div>
                        <div className="blind-toggle" title="Hide labels made by other annotators">
                            <input id="blind-mode" type="checkbox" checked={blindMode} onChange={(e) => setBlindMode(e.target.checked)} />
                            <label htmlFor="blind-mode">Blind mode: show only my labels{blindMode && hiddenCount > 0 ? ` (${hiddenCount} hidden)` : ''}</label>
                        </div>

                        <div className="viewer-section">
                            <h4>Labels ({visibleTemporal.length})</h4>
                            {visibleTemporal.length > 0 ? (
                                <ul className="viewer-list">
                                    {[...visibleTemporal].sort((a, b) => (a.frame_index ?? a.start_frame) - (b.frame_index ?? b.start_frame)).map(anno => (
                                        <li key={anno.annotation_id} className="viewer-item">
                                            <div className="viewer-item-info">
                                                <span className="viewer-item-label">
                                                    {anno.label}{anno.confidence === 'uncertain' ? ' (uncertain)' : ''}
                                                    {contactLabels.includes(anno.label) && anno.frame_index != null
                                                        ? (boundingBoxes.some(b => b.temporal_annotation_id === anno.annotation_id) ? ' ▣ box' : ' ⚠ no box')
                                                        : ''}
                                                </span>
                                                {anno.frame_index != null ? (
                                                    <span className="viewer-item-meta">Frame {anno.frame_index}</span>
                                                ) : anno.start_frame != null && anno.end_frame != null ? (
                                                    <span className="viewer-item-meta">Frames {anno.start_frame}-{anno.end_frame}</span>
                                                ) : null}
                                            </div>
                                            <button className="viewer-delete" onClick={() => handleDeleteAnnotation(anno.annotation_id)}>&times;</button>
                                        </li>
                                    ))}
                                </ul>
                            ) : (
                                <p className="viewer-empty">None yet</p>
                            )}
                        </div>

                        <div className="viewer-section">
                            <h4>Bounding Boxes ({boundingBoxes.length})</h4>
                            {boundingBoxes.length > 0 ? (
                                <ul className="viewer-list">
                                    {boundingBoxes.map(bbox => (
                                        <li key={bbox.bbox_id} className="viewer-item">
                                            <div className="viewer-item-info">
                                                <span className="viewer-item-label">
                                                    {bbox.part_label}{bbox.coordinate_space !== 'source_pixels' ? ' (legacy, unusable)' : ''}
                                                </span>
                                                <span className="viewer-item-meta">Frame {bbox.frame_index} · {Math.round(bbox.width)}×{Math.round(bbox.height)} px</span>
                                            </div>
                                            <button className="viewer-delete" onClick={() => handleDeleteBbox(bbox.bbox_id)}>&times;</button>
                                        </li>
                                    ))}
                                </ul>
                            ) : (
                                <p className="viewer-empty">None yet</p>
                            )}
                        </div>
                    </div>
                )}
            </div>
        </div>
    );
};

export default LabelingInterface;
