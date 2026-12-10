import React, { useState, useEffect, forwardRef, useImperativeHandle } from 'react';
import { basePath } from '../../api/client';
import { useProject } from '../../contexts/ProjectContext';
import { LABEL_TEMPLATES } from '../../data/labelTemplates';
import './AnnotationPanel.css';

const fallDetectionTemplate = LABEL_TEMPLATES.find(t => t.id === 'fall_detection');
const DEFAULT_EVENT_TYPES = fallDetectionTemplate.schema.event_types;
const DEFAULT_BODY_PARTS = fallDetectionTemplate.schema.body_parts;

const AnnotationPanel = forwardRef(({
  videoId,
  currentFrame,
  currentTime,
  frameRate,
  nFrames,
  isPaused = true,
  duration,
  onBoundingBoxActivate,
  isBoundingBoxActive,
  onAnnotationSaved,
  notify,
  onSeek
}, ref) => {
  const { currentProject, updateProject } = useProject();

  // Annotator identity (persisted in localStorage)
  const [annotatorName, setAnnotatorName] = useState(
    () => localStorage.getItem('annotator_name') || ''
  );

  const handleAnnotatorNameChange = (e) => {
    const name = e.target.value;
    setAnnotatorName(name);
    localStorage.setItem('annotator_name', name);
  };

  // Dynamic label types (loaded from project, fallback to defaults)
  const [eventTypes, setEventTypes] = useState(DEFAULT_EVENT_TYPES);
  const [bodyParts, setBodyParts] = useState(DEFAULT_BODY_PARTS);
  const [showAddEventType, setShowAddEventType] = useState(false);
  const [showAddBodyPart, setShowAddBodyPart] = useState(false);
  const [newEventType, setNewEventType] = useState('');
  const [newBodyPart, setNewBodyPart] = useState('');
  const [showTemplateLoader, setShowTemplateLoader] = useState(false);

  // States for temporal annotation
  const [temporalAnnotations, setTemporalAnnotations] = useState([]);
  const [bboxAnnotations, setBboxAnnotations] = useState([]);
  const [annotationLabel, setAnnotationLabel] = useState('');
  const [startFrame, setStartFrame] = useState(null);
  const [endFrame, setEndFrame] = useState(null);
  const [confidence, setConfidence] = useState('certain');
  const [notes, setNotes] = useState('');
  const frameInfoReady = frameRate > 0 && nFrames > 0;
  // Paired mode: every box label is also a contact label -> picking the label arms box drawing, and
  // confirming the box saves label + box together (POST /api/contacts).
  const pairedMode = bodyParts.length > 0 && bodyParts.every(p => eventTypes.includes(p));
  const isContactLabel = (l) => pairedMode && bodyParts.includes(l);
  const frameToTime = (f) => (frameRate > 0 ? f / frameRate : 0);

  // Annotation mode
  const [rangeMode, setRangeMode] = useState(false);

  // States for bounding box annotation
  const [selectedBodyPart, setSelectedBodyPart] = useState('');

  // Load label config from project
  useEffect(() => {
    if (currentProject?.annotation_schema) {
      const schema = currentProject.annotation_schema;
      if (schema.event_types) {
        setEventTypes(schema.event_types);
      }
      if (schema.body_parts) {
        setBodyParts(schema.body_parts);
        setSelectedBodyPart(schema.body_parts.length > 0 ? schema.body_parts[0] : '');
        if (schema.body_parts.length === 0 && isBoundingBoxActive) onBoundingBoxActivate(false, '');
      }
    } else {
      setEventTypes(DEFAULT_EVENT_TYPES);
      setBodyParts(DEFAULT_BODY_PARTS);
    }
  }, [currentProject?.project_id]);

  const persistSchema = async (updatedEventTypes, updatedBodyParts) => {
    if (!currentProject?.project_id) return;
    try {
      await updateProject(currentProject.project_id, {
        annotation_schema: {
          event_types: updatedEventTypes,
          body_parts: updatedBodyParts,
        }
      });
    } catch (error) {
      console.error('Error saving annotation schema:', error);
    }
  };

  const handleAddEventType = () => {
    const trimmed = newEventType.trim();
    if (!trimmed) return;
    if (eventTypes.includes(trimmed)) return;
    const updated = [...eventTypes, trimmed];
    setEventTypes(updated);
    persistSchema(updated, bodyParts);
    setNewEventType('');
    setShowAddEventType(false);
  };

  const handleAddBodyPart = () => {
    const trimmed = newBodyPart.trim().toLowerCase();
    if (!trimmed) return;
    if (bodyParts.includes(trimmed)) return;
    const updated = [...bodyParts, trimmed];
    setBodyParts(updated);
    persistSchema(eventTypes, updated);
    setNewBodyPart('');
    setShowAddBodyPart(false);
  };

  const [templateTarget, setTemplateTarget] = useState(null); // { template, target: 'temporal'|'bbox'|'both' }

  const applyTemplate = (template, target) => {
    const label = target === 'both' ? 'temporal and bounding box labels'
      : target === 'temporal' ? 'temporal labels' : 'bounding box labels';
    if (!window.confirm(`Replace ${label} with "${template.name}"? Existing annotations won't be affected.`)) return;

    let newEventTypes = eventTypes;
    let newBodyParts = bodyParts;
    if (target === 'temporal' || target === 'both') {
      newEventTypes = template.schema.event_types;
      setEventTypes(newEventTypes);
    }
    if (target === 'bbox' || target === 'both') {
      newBodyParts = template.schema.body_parts;
      setBodyParts(newBodyParts);
      if (newBodyParts.length > 0) {
        setSelectedBodyPart(newBodyParts[0]);
      }
    }
    persistSchema(newEventTypes, newBodyParts);
    setShowTemplateLoader(false);
    setTemplateTarget(null);
  };

  // Fetch annotations when video changes
  useEffect(() => {
    if (videoId) {
      fetchTemporalAnnotations();
      fetchBboxAnnotations();
    }
  }, [videoId]);

  // Poll for bbox updates when bbox mode is active
  useEffect(() => {
    if (videoId && isBoundingBoxActive) {
      const interval = setInterval(() => {
        fetchBboxAnnotations();
      }, 3000);
      return () => clearInterval(interval);
    }
  }, [videoId, isBoundingBoxActive]);

  const fetchTemporalAnnotations = async () => {
    try {
      const response = await fetch(`${basePath}/api/annotations/${videoId}`);
      if (response.ok) {
        const data = await response.json();
        setTemporalAnnotations(data);
      }
    } catch (error) {
      console.error('Error fetching temporal annotations:', error);
    }
  };

  const fetchBboxAnnotations = async () => {
    try {
      const response = await fetch(`${basePath}/api/bbox-annotations/${videoId}`);
      if (response.ok) {
        const data = await response.json();
        setBboxAnnotations(data);
      } else {
        setBboxAnnotations([]);
      }
    } catch (error) {
      console.error('Error fetching bounding box annotations:', error);
      setBboxAnnotations([]);
    }
  };

  const handleSetStart = () => isPaused && setStartFrame(currentFrame);
  const handleSetEnd = () => isPaused && setEndFrame(currentFrame);

  // Reset in-progress range/notes when switching videos
  useEffect(() => {
    setStartFrame(null);
    setEndFrame(null);
    setNotes('');
    setConfidence('certain');
  }, [videoId]);

  const handleLabelChange = (e) => {
    const l = e.target.value;
    setAnnotationLabel(l);
    if (pairedMode) {
      if (!rangeMode && isContactLabel(l)) onBoundingBoxActivate(true, l);
      else onBoundingBoxActivate(false, '');
    }
  };

  const handleSaveTemporalAnnotation = async () => {
    if (!annotationLabel) {
      alert('Please select a label');
      return;
    }
    if (!isPaused) {
      alert('Pause on the frame before labeling');
      return;
    }
    if (!rangeMode && isContactLabel(annotationLabel) &&
        !window.confirm(`Save "${annotationLabel}" at frame ${currentFrame} WITHOUT a box?\n\n` +
                        'Only do this if the body part is not visible. Otherwise drag a box on the video instead.')) {
      return;
    }
    if (!annotatorName.trim()) {
      alert('Enter your annotator name first (required for inter-rater reliability)');
      return;
    }
    if (rangeMode && (startFrame === null || endFrame === null)) {
      alert('Please set start and end frames');
      return;
    }
    if (rangeMode && startFrame > endFrame) {
      alert(`Start frame (${startFrame}) is after end frame (${endFrame})`);
      return;
    }

    // Frames are authoritative; the server derives times from them.
    const payload = {
      video_id: videoId,
      label: annotationLabel,
      annotator_name: annotatorName.trim(),
      confidence,
      notes: notes.trim() || null,
    };

    if (rangeMode) {
      payload.start_frame = startFrame;
      payload.end_frame = endFrame;
    } else {
      payload.frame_index = currentFrame;
    }

    try {
      const response = await fetch(`${basePath}/api/annotations`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });

      if (response.ok) {
        const savedData = await response.clone().json().catch(() => ({}));
        if (savedData.snapped_from != null && notify) {
          notify(`Saved at frame ${savedData.frame_index}, the first frame of that picture (you were on ${savedData.snapped_from}, which repeats it).`);
          onSeek && onSeek(savedData.frame_index);
        }
        const savedLabel = annotationLabel;
        setAnnotationLabel('');
        setStartFrame(null);
        setEndFrame(null);
        setNotes('');
        setConfidence('certain');
        fetchTemporalAnnotations();
        onAnnotationSaved && onAnnotationSaved();
        if (pairedMode) onBoundingBoxActivate(false, '');
        void savedLabel;
      } else {
        const errorData = await response.json();
        alert(`Failed to save annotation: ${errorData.detail || 'Unknown error'}`);
      }
    } catch (error) {
      console.error('Error saving annotation:', error);
      alert('Error saving annotation');
    }
  };

  const handleDeleteAnnotation = async (annotationId) => {
    if (!window.confirm('Are you sure you want to delete this annotation?')) return;

    try {
      const response = await fetch(`${basePath}/api/annotations/${annotationId}`, {
        method: 'DELETE',
      });
      if (response.ok) {
        fetchTemporalAnnotations();
      } else {
        const errorData = await response.json();
        alert(`Failed to delete annotation: ${errorData.error || 'Unknown error'}`);
      }
    } catch (error) {
      console.error('Error deleting annotation:', error);
    }
  };

  const handleDeleteBbox = async (bboxId) => {
    if (!window.confirm('Are you sure you want to delete this bounding box?')) return;
    try {
      const response = await fetch(`${basePath}/api/bbox-annotations/${bboxId}`, { method: 'DELETE' });
      if (response.ok) {
        setBboxAnnotations(prev => prev.filter(box => box.bbox_id !== bboxId));
      }
    } catch (error) {
      console.error('Error deleting bounding box:', error);
    }
  };

  const handleBodyPartChange = (e) => {
    setSelectedBodyPart(e.target.value);
    if (isBoundingBoxActive) {
      onBoundingBoxActivate(true, e.target.value);
    }
  };

  const toggleBoundingBoxMode = () => {
    const newState = !isBoundingBoxActive;
    onBoundingBoxActivate(newState, selectedBodyPart);
  };

  useImperativeHandle(ref, () => ({
    fetchBboxAnnotations,
    getContactMeta: () => ({ confidence, notes: notes.trim() || null }),
    contactSaved: () => {
      setAnnotationLabel('');
      setNotes('');
      setConfidence('certain');
      fetchTemporalAnnotations();
    },
  }));

  // Switching to range mode (Fall) disarms box drawing
  useEffect(() => {
    if (pairedMode && rangeMode && isBoundingBoxActive) onBoundingBoxActivate(false, '');
  }, [rangeMode]);

  return (
    <div className="annotation-panel">

      {/* Annotator Identity */}
      <div className="annotator-name-section">
        <label>Annotator:</label>
        <input
          type="text"
          value={annotatorName}
          onChange={handleAnnotatorNameChange}
          placeholder="Your name (signs your annotations)"
          className="annotator-name-input"
        />
      </div>

      {/* Template Loader */}
      <div className="template-loader-section">
        <button
          className="load-template-btn"
          onClick={() => { setShowTemplateLoader(!showTemplateLoader); setTemplateTarget(null); }}
          type="button"
        >
          {showTemplateLoader ? 'Cancel' : 'Load Template'}
        </button>
        {showTemplateLoader && !templateTarget && (
          <div className="template-loader">
            {LABEL_TEMPLATES.map(template => (
              <button
                key={template.id}
                className="template-loader-item"
                onClick={() => setTemplateTarget(template)}
              >
                <strong>{template.name}</strong>
                <span>{template.description}</span>
              </button>
            ))}
          </div>
        )}
        {showTemplateLoader && templateTarget && (
          <div className="template-loader">
            <div className="template-apply-header">Apply "{templateTarget.name}" to:</div>
            <button className="template-loader-item" onClick={() => applyTemplate(templateTarget, 'temporal')}>
              <strong>Temporal Labels</strong>
              <span>{templateTarget.schema.event_types.length > 0 ? templateTarget.schema.event_types.join(', ') : 'Empty'}</span>
            </button>
            <button className="template-loader-item" onClick={() => applyTemplate(templateTarget, 'bbox')}>
              <strong>Bounding Box Labels</strong>
              <span>{templateTarget.schema.body_parts.length > 0 ? templateTarget.schema.body_parts.slice(0, 5).join(', ') + (templateTarget.schema.body_parts.length > 5 ? '...' : '') : 'Empty'}</span>
            </button>
            <button className="template-loader-item apply-both" onClick={() => applyTemplate(templateTarget, 'both')}>
              <strong>Both</strong>
              <span>Apply all labels from this template</span>
            </button>
          </div>
        )}
      </div>

      {/* Current Frame/Time Information */}
      <div className="current-frame-info">
        <div className="frame-indicator">
          <span>Current Frame:</span>
          <span>{frameInfoReady ? `${currentFrame} / ${nFrames - 1}` : '…'}</span>
        </div>
        <div className="frame-indicator">
          <span>Current Time:</span>
          <span>{frameInfoReady ? `${frameToTime(currentFrame).toFixed(3)}s @ ${Number.isInteger(frameRate) ? frameRate : frameRate.toFixed(3)} fps` : '…'}</span>
        </div>
      </div>

      {/* Annotation Section */}
      <h3>Annotation</h3>
      <div className="form-group">
        <label>Label:</label>
        <div className="label-select-row">
          <select value={annotationLabel} onChange={handleLabelChange}>
            <option value="">Select a label</option>
            {eventTypes.map(type => (
              <option key={type} value={type}>{type}</option>
            ))}
          </select>
          <button
            className="add-label-btn"
            onClick={() => setShowAddEventType(!showAddEventType)}
            title="Add custom label"
            type="button"
          >+</button>
        </div>
        {showAddEventType && (
          <div className="add-label-form">
            <input
              type="text"
              value={newEventType}
              onChange={(e) => setNewEventType(e.target.value)}
              placeholder="New label"
              onKeyDown={(e) => e.key === 'Enter' && handleAddEventType()}
            />
            <button onClick={handleAddEventType} type="button">Add</button>
          </div>
        )}
      </div>

      <div className="annotation-mode-toggle">
        <button
          className={`mode-btn ${!rangeMode ? 'active' : ''}`}
          onClick={() => setRangeMode(false)}
        >Frame</button>
        <button
          className={`mode-btn ${rangeMode ? 'active' : ''}`}
          onClick={() => setRangeMode(true)}
        >Range</button>
      </div>

      {!rangeMode ? (
        <div className="frame-indicator current">
          <span>Frame:</span>
          <span>{currentFrame}</span>
        </div>
      ) : (
        <>
          <div className="frame-marking-buttons">
            <button className="mark-start-btn" onClick={handleSetStart}>
              Set Start {startFrame !== null ? `(${startFrame})` : "(Not Set)"}
            </button>
            <button className="mark-end-btn" onClick={handleSetEnd}>
              Set End {endFrame !== null ? `(${endFrame})` : "(Not Set)"}
            </button>
          </div>
          {startFrame !== null && (
            <div className="frame-indicator start-frame">
              <span>Start:</span>
              <span>Frame {startFrame} ({frameToTime(startFrame).toFixed(3)}s)</span>
            </div>
          )}
          {endFrame !== null && (
            <div className="frame-indicator end-frame">
              <span>End:</span>
              <span>Frame {endFrame} ({frameToTime(endFrame).toFixed(3)}s)</span>
            </div>
          )}
        </>
      )}

      <div className="annotation-mode-toggle" title="Mark 'uncertain' when the contact frame or body part is ambiguous (occlusion, off-screen, blur)">
        <button
          className={`mode-btn ${confidence === 'certain' ? 'active' : ''}`}
          onClick={() => setConfidence('certain')}
          type="button"
        >Certain</button>
        <button
          className={`mode-btn ${confidence === 'uncertain' ? 'active' : ''}`}
          onClick={() => setConfidence('uncertain')}
          type="button"
        >Uncertain</button>
      </div>

      <div className="form-group">
        <input
          type="text"
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
          placeholder="Notes (optional, e.g. contact on chair, partly occluded)"
          className="annotator-name-input"
        />
      </div>

      <button
        className="save-button"
        onClick={handleSaveTemporalAnnotation}
        disabled={!frameInfoReady || !isPaused || !annotationLabel || !annotatorName.trim() || (rangeMode && (startFrame === null || endFrame === null))}
        title={!annotatorName.trim() ? 'Enter your annotator name first' : !frameInfoReady ? 'Waiting for frame-accurate video' : !isPaused ? 'Pause on the contact frame to label' : ''}
      >
        {pairedMode && !rangeMode && isContactLabel(annotationLabel) ? 'Save without box' : 'Save Annotation'}
      </button>

      {pairedMode ? (
        <div className="bbox-instructions paired-help">
          <p><strong>Contacts:</strong> pause on the contact frame → pick the label above → drag a tight box around
             that body part → <kbd>Enter</kbd> to save. Label and box are saved together.</p>
          {isBoundingBoxActive && <p>Drawing <strong>{annotationLabel}</strong> on frame {currentFrame}{!isPaused ? ' (pause first)' : ''}. <kbd>Esc</kbd> cancels; right-click a box to delete that contact.</p>}
        </div>
      ) : (
      <>
      <h3>Bounding Box Annotation</h3>
      <div className="form-group">
        <label>Body Part:</label>
        <div className="label-select-row">
          <select value={selectedBodyPart} onChange={handleBodyPartChange}>
            {bodyParts.map(part => (
              <option key={part} value={part}>{part}</option>
            ))}
          </select>
          <button
            className="add-label-btn"
            onClick={() => setShowAddBodyPart(!showAddBodyPart)}
            title="Add custom body part"
            type="button"
          >+</button>
        </div>
        {showAddBodyPart && (
          <div className="add-label-form">
            <input
              type="text"
              value={newBodyPart}
              onChange={(e) => setNewBodyPart(e.target.value)}
              placeholder="New body part"
              onKeyDown={(e) => e.key === 'Enter' && handleAddBodyPart()}
            />
            <button onClick={handleAddBodyPart} type="button">Add</button>
          </div>
        )}
      </div>

      {bodyParts.length === 0 && (
        <p className="bbox-instructions">
          This project defines no bounding-box body parts (not part of the impact protocol). Add one with + to draw boxes.
        </p>
      )}
      <button
        className={`bbox-button ${isBoundingBoxActive ? 'active' : ''}`}
        onClick={toggleBoundingBoxMode}
        disabled={!selectedBodyPart}
      >
        {isBoundingBoxActive ? 'Disable' : 'Enable'} Bounding Box Mode
      </button>

      {isBoundingBoxActive && (
        <div className="bbox-instructions">
          <p>Drag a tight box around the <strong>{selectedBodyPart}</strong> on frame {currentFrame}
             {!isPaused ? ' (pause first)' : ''}. Right-click a box to delete it.</p>
        </div>
      )}

      </>
      )}
    </div>
  );
});

export default AnnotationPanel;
