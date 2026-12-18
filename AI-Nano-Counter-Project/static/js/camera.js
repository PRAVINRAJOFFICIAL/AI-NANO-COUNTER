(() => {
    const video = document.getElementById("videoFeed");
    if (!video) return;

    const canvas = document.getElementById("detectionOverlay");
    const context = canvas.getContext("2d");
    const overlay = document.getElementById("overlay");
    const overlayTitle = document.getElementById("overlayTitle");
    const overlayMessage = document.getElementById("overlayMessage");
    const startButton = document.getElementById("startBtn");
    const stopButton = document.getElementById("stopBtn");
    const captureButton = document.getElementById("captureBtn");
    const cameraStatus = document.getElementById("cameraStatus");
    const totalObjects = document.getElementById("totalObjects");
    const fpsValue = document.getElementById("fps");
    const modelStatus = document.getElementById("modelStatus");
    const detectionStatus = document.getElementById("detectStatus");
    const streamStatus = document.getElementById("streamStatus");
    const streamStatusMirror = document.getElementById("streamStatusMirror");
    const objectList = document.getElementById("objectList");
    const objectCount = document.getElementById("objectCount");
    const sessionLabel = document.getElementById("cameraSessionId");
    const reportLink = document.getElementById("sessionReportLink");
    const errorMessage = document.getElementById("cameraError");
    const facingSelect = document.getElementById("cameraFacing");
    const deviceSelect = document.getElementById("cameraSelect");
    const endpoints = window.cameraEndpoints;
    let mediaStream = null;
    let currentSessionId = null;
    let sessionRunning = false;
    let frameLoopPromise = null;
    let stopPromise = null;

    totalObjects.textContent = "—";
    fpsValue.textContent = "—";
    objectCount.textContent = "Waiting";
    modelStatus.textContent = "Not loaded";

    function setStatus(cameraLabel, state, streamLabel = cameraLabel, detectionLabel = cameraLabel) {
        cameraStatus.textContent = cameraLabel;
        cameraStatus.className = state;
        streamStatus.textContent = streamLabel;
        streamStatusMirror.textContent = streamLabel;
        detectionStatus.textContent = detectionLabel;
    }

    function stopMediaTracks() {
        if (mediaStream) {
            mediaStream.getTracks().forEach(track => track.stop());
            mediaStream = null;
        }
        video.srcObject = null;
        context.clearRect(0, 0, canvas.width, canvas.height);
    }

    function renderObjects(objects, running) {
        const entries = Object.entries(objects || {});
        objectCount.textContent = running
            ? `${entries.reduce((total, [, count]) => total + count, 0)} objects`
            : "Waiting";
        objectList.replaceChildren();

        if (!entries.length) {
            const emptyState = document.createElement("div");
            emptyState.className = "empty-state";
            const title = document.createElement("strong");
            title.textContent = running ? "No objects detected" : "No live frame yet";
            const message = document.createElement("p");
            message.textContent = running
                ? "No objects were detected in the latest processed frame."
                : "Start the camera to begin.";
            emptyState.append(title, message);
            objectList.append(emptyState);
            return;
        }

        entries.forEach(([name, count]) => {
            const row = document.createElement("div");
            row.className = "object-item";
            const label = document.createElement("span");
            label.textContent = name;
            const value = document.createElement("b");
            value.textContent = count;
            row.append(label, value);
            objectList.append(row);
        });
    }

    function drawDetections(detections, frameWidth, frameHeight) {
        if (!canvas.width || !canvas.height) return;
        context.clearRect(0, 0, canvas.width, canvas.height);
        const scaleX = canvas.width / frameWidth;
        const scaleY = canvas.height / frameHeight;
        context.lineWidth = Math.max(2, canvas.width / 480);
        context.font = `${Math.max(14, canvas.width / 48)}px sans-serif`;
        detections.forEach(detection => {
            const [x1, y1, x2, y2] = detection.bbox;
            const left = x1 * scaleX;
            const top = y1 * scaleY;
            const width = (x2 - x1) * scaleX;
            const height = (y2 - y1) * scaleY;
            const label = detection.confidence == null
                ? detection.class_name
                : `${detection.class_name} ${(detection.confidence * 100).toFixed(1)}%`;
            context.strokeStyle = "#00e5ff";
            context.fillStyle = "#00e5ff";
            context.strokeRect(left, top, width, height);
            const labelWidth = context.measureText(label).width + 12;
            const labelHeight = Math.max(22, canvas.width / 32);
            context.fillRect(left, Math.max(0, top - labelHeight), labelWidth, labelHeight);
            context.fillStyle = "#081014";
            context.fillText(label, left + 6, Math.max(labelHeight - 5, top - 6));
        });
    }

    function updateResult(data) {
        modelStatus.textContent = data.model_loaded ? "Loaded" : "Not loaded";
        totalObjects.textContent = String(data.total);
        fpsValue.textContent = data.fps > 0 ? Number(data.fps).toFixed(1) : "—";
        fpsValue.title = `YOLO inference took ${Math.round(Number(data.inference_ms) || 0)} ms per frame.`;
        detectionStatus.textContent = `Inference active · ${Math.round(Number(data.inference_ms) || 0)} ms`;
        setStatus("Active", "running", "Receiving frames", detectionStatus.textContent);
        renderObjects(data.objects, true);
        drawDetections(data.detections, data.frame_width, data.frame_height);
    }

    function cameraError(error) {
        if (error && error.name === "NotAllowedError") {
            return "Camera permission was denied. Allow camera access in your browser settings, then try again.";
        }
        if (error && error.name === "NotFoundError") {
            return "No camera was found on this device.";
        }
        if (error && error.name === "NotReadableError") {
            return "The camera is already in use or unavailable. Close other camera apps and try again.";
        }
        if (error && error.name === "OverconstrainedError") {
            return "The selected camera is unavailable. Choose another device or facing.";
        }
        if (!window.isSecureContext && window.location.hostname !== "localhost") {
            return "Camera access requires HTTPS on a public website.";
        }
        return error && error.message
            ? error.message
            : "The browser could not access this camera.";
    }

    function showError(message) {
        sessionRunning = false;
        stopMediaTracks();
        overlayTitle.textContent = "Camera error";
        overlayMessage.textContent = message;
        overlay.hidden = false;
        errorMessage.textContent = message;
        errorMessage.hidden = false;
        setStatus("Error", "stopped", "Error", "Error");
        startButton.disabled = Boolean(currentSessionId);
        stopButton.disabled = !currentSessionId;
        captureButton.disabled = true;
        facingSelect.disabled = false;
        deviceSelect.disabled = false;
    }

    async function enumerateCameras() {
        if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return;
        const selectedId = mediaStream && mediaStream.getVideoTracks()[0]
            ? mediaStream.getVideoTracks()[0].getSettings().deviceId
            : "";
        const devices = await navigator.mediaDevices.enumerateDevices();
        const cameras = devices.filter(device => device.kind === "videoinput");
        deviceSelect.replaceChildren();
        const defaultOption = document.createElement("option");
        defaultOption.value = "";
        defaultOption.textContent = "Use selected facing";
        deviceSelect.append(defaultOption);
        cameras.forEach((device, index) => {
            const option = document.createElement("option");
            option.value = device.deviceId;
            option.textContent = device.label || `Camera ${index + 1}`;
            deviceSelect.append(option);
        });
        deviceSelect.value = selectedId;
        deviceSelect.disabled = cameras.length < 2;
    }

    function captureFrameBlob() {
        if (!video.videoWidth || !video.videoHeight) {
            return Promise.reject(new Error("The browser camera has not produced a frame yet."));
        }
        const ratio = Math.min(
            1,
            endpoints.maxDimension / Math.max(video.videoWidth, video.videoHeight)
        );
        const width = Math.max(1, Math.round(video.videoWidth * ratio));
        const height = Math.max(1, Math.round(video.videoHeight * ratio));
        const frameCanvas = document.createElement("canvas");
        frameCanvas.width = width;
        frameCanvas.height = height;
        frameCanvas.getContext("2d", { alpha: false }).drawImage(video, 0, 0, width, height);
        return new Promise((resolve, reject) => {
            frameCanvas.toBlob(blob => {
                if (blob) resolve(blob);
                else reject(new Error("The browser could not encode a camera frame."));
            }, "image/jpeg", 0.78);
        });
    }

    async function sendFrame(sessionId) {
        const image = await captureFrameBlob();
        const frameUrl = endpoints.frame.replace(
            "__SESSION_ID__",
            encodeURIComponent(sessionId)
        );
        const response = await fetch(frameUrl, {
            method: "POST",
            headers: { "Content-Type": "image/jpeg" },
            body: image,
            cache: "no-store"
        });
        const data = await response.json();
        if (response.status === 429) {
            const retryAfter = Number(response.headers.get("Retry-After")) || 1;
            const delay = Math.min(
                retryAfter * 1000,
                Math.max(100, endpoints.frameInterval)
            );
            await new Promise(resolve => window.setTimeout(resolve, delay));
            return null;
        }
        if (!response.ok || !data.success) {
            throw new Error(data.error || "The server could not process this camera frame.");
        }
        return data;
    }

    async function runFrameLoop(sessionId) {
        while (sessionRunning && currentSessionId === sessionId) {
            const requestStarted = performance.now();
            try {
                const result = await sendFrame(sessionId);
                if (result) updateResult(result);
            } catch (error) {
                showError(error.message);
                return;
            }
            const delay = Math.max(
                0,
                endpoints.frameInterval - (performance.now() - requestStarted)
            );
            if (delay) await new Promise(resolve => window.setTimeout(resolve, delay));
        }
    }

    async function postStop(sessionId) {
        const response = await fetch(endpoints.stop, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ session_id: sessionId }),
            cache: "no-store"
        });
        const data = await response.json();
        if (!response.ok || !data.success) {
            throw new Error(data.error || "The camera session could not be finalized.");
        }
        return data;
    }

    function showStopped(data) {
        currentSessionId = null;
        sessionRunning = false;
        stopMediaTracks();
        startButton.disabled = false;
        stopButton.disabled = true;
        captureButton.disabled = true;
        facingSelect.disabled = false;
        deviceSelect.disabled = false;
        setStatus("Stopped", "idle", "Offline", "Stopped");
        if (data.warning) {
            errorMessage.textContent = data.warning;
            errorMessage.hidden = false;
        }
        if (data.report_url) window.location.assign(data.report_url);
    }

    startButton.onclick = async () => {
        if (sessionRunning || currentSessionId) return;
        startButton.disabled = true;
        stopButton.disabled = true;
        captureButton.disabled = true;
        facingSelect.disabled = true;
        deviceSelect.disabled = true;
        errorMessage.hidden = true;
        reportLink.hidden = true;
        overlayTitle.textContent = "Requesting camera access";
        overlayMessage.textContent = "Allow access in your browser when prompted.";
        overlay.hidden = false;
        setStatus("Starting", "idle", "Waiting for camera", "Waiting for YOLO inference");

        try {
            if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
                throw new Error(
                    window.isSecureContext
                        ? "This browser does not support camera access."
                        : "Camera access requires HTTPS on a public website."
                );
            }
            const selectedDevice = deviceSelect.value;
            const videoConstraints = selectedDevice
                ? { deviceId: { exact: selectedDevice } }
                : { facingMode: { ideal: facingSelect.value } };
            mediaStream = await navigator.mediaDevices.getUserMedia({
                audio: false,
                video: {
                    ...videoConstraints,
                    width: { ideal: 1280 },
                    height: { ideal: 720 }
                }
            });
            video.srcObject = mediaStream;
            await video.play();
            await enumerateCameras();
            deviceSelect.disabled = true;
            canvas.width = video.videoWidth;
            canvas.height = video.videoHeight;
            document.querySelector(".camera-container").style.aspectRatio =
                `${video.videoWidth} / ${video.videoHeight}`;

            const response = await fetch(endpoints.start, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                cache: "no-store"
            });
            const data = await response.json();
            if (!response.ok || !data.success) {
                throw new Error(data.error || "Could not start a camera session.");
            }
            currentSessionId = data.session_id;
            sessionLabel.textContent = `${data.public_report_id} · started ${data.started_at}`;
            sessionRunning = true;
            stopButton.disabled = false;
            captureButton.disabled = false;
            overlay.hidden = true;
            frameLoopPromise = runFrameLoop(currentSessionId);
            await frameLoopPromise;
            frameLoopPromise = null;
        } catch (error) {
            showError(cameraError(error));
            if (!currentSessionId) {
                sessionLabel.textContent = "No camera session started.";
                startButton.disabled = false;
                facingSelect.disabled = false;
                deviceSelect.disabled = false;
            }
        }
    };

    stopButton.onclick = async () => {
        const sessionId = currentSessionId;
        if (!sessionId || stopPromise) return;
        stopButton.disabled = true;
        sessionRunning = false;
        stopMediaTracks();
        stopPromise = (async () => {
            try {
                if (frameLoopPromise) await frameLoopPromise;
                showStopped(await postStop(sessionId));
            } catch (error) {
                stopButton.disabled = false;
                errorMessage.textContent = `Camera shutdown was not confirmed: ${error.message}. Retry Stop to finalize the saved report.`;
                errorMessage.hidden = false;
                sessionLabel.textContent = `Session ${sessionId} · shutdown not confirmed`;
            } finally {
                stopPromise = null;
            }
        })();
        await stopPromise;
    };

    captureButton.onclick = () => {
        if (!video.videoWidth || !video.videoHeight) return;
        const capture = document.createElement("canvas");
        capture.width = video.videoWidth;
        capture.height = video.videoHeight;
        const captureContext = capture.getContext("2d");
        captureContext.drawImage(video, 0, 0);
        captureContext.drawImage(canvas, 0, 0);
        const link = document.createElement("a");
        link.download = "ai-nano-counter-capture.png";
        link.href = capture.toDataURL("image/png");
        link.click();
    };

    window.addEventListener("pagehide", () => {
        stopMediaTracks();
        if (!currentSessionId) return;
        const payload = JSON.stringify({ session_id: currentSessionId });
        const body = new Blob([payload], { type: "application/json" });
        if (!navigator.sendBeacon || !navigator.sendBeacon(endpoints.stop, body)) {
            void fetch(endpoints.stop, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: payload,
                keepalive: true
            }).catch(error => console.error("Could not finalize camera session on page exit.", error));
        }
    });

    navigator.mediaDevices?.addEventListener?.("devicechange", () => {
        if (!sessionRunning && mediaStream) {
            void enumerateCameras().catch(() => {
                deviceSelect.disabled = true;
            });
        }
    });

    fetch(endpoints.counts, { cache: "no-store" })
        .then(response => response.json())
        .then(data => {
            modelStatus.textContent = data.model_loaded ? "Loaded" : "Not loaded";
            if (
                data.session_id
                && ["starting", "running", "error"].includes(data.status)
            ) {
                currentSessionId = data.session_id;
                startButton.disabled = true;
                stopButton.disabled = false;
                overlayTitle.textContent = "Session needs stopping";
                overlayMessage.textContent =
                    "A previous browser session is still active on the server. Stop it to save the report.";
                overlay.hidden = false;
                sessionLabel.textContent = `Session ${currentSessionId} · waiting for Stop`;
                setStatus("Idle", "idle", "Offline", "Session awaiting Stop");
                if (data.error) {
                    errorMessage.textContent = data.error;
                    errorMessage.hidden = false;
                }
                renderObjects(data.objects, false);
            }
        })
        .catch(() => {
            modelStatus.textContent = "Unavailable";
        });
})();
