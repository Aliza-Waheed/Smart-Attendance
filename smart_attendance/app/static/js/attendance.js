/**
 * Student Mark Attendance interactive controller:
 *   Step 1: QR Scanner (with manual session code fallback) + pre-validation
 *   Step 2: Live Face Verification capture
 *   Step 3: Browser Geolocation capture
 *   Step 4: Submit to /attendance/submit and display detailed verification breakdown
 */
document.addEventListener("DOMContentLoaded", () => {
    const subjectSelect = document.getElementById("subjectSelect");
    const subjectStatusBox = document.getElementById("subjectStatusBox");
    const codeInput = document.getElementById("sessionCodeInput");
    const validateCodeBtn = document.getElementById("validateCodeBtn");
    const codeStatusBox = document.getElementById("codeStatusBox");

    const toggleQrBtn = document.getElementById("toggleQrScannerBtn");
    const qrReaderWrap = document.getElementById("qrReaderWrapper");
    const qrStatusEl = document.getElementById("qrScannerStatus");

    const faceVideo = document.getElementById("faceVideo");
    const facePreview = document.getElementById("facePreview");
    const faceStatusEl = document.getElementById("faceCameraStatus");
    const startFaceBtn = document.getElementById("startFaceCameraBtn");
    const captureFaceBtn = document.getElementById("captureFaceBtn");
    const retakeFaceBtn = document.getElementById("retakeFaceBtn");

    const getLocationBtn = document.getElementById("getLocationBtn");
    const locationStatusEl = document.getElementById("locationStatus");
    const latDisplay = document.getElementById("latDisplay");
    const lonDisplay = document.getElementById("lonDisplay");
    const distanceDisplay = document.getElementById("distanceDisplay");
    const accuracyDisplay = document.getElementById("accuracyDisplay");
    const zoneRadiusBadge = document.getElementById("zoneRadiusBadge");
    const zoneDescription = document.getElementById("zoneDescription");

    const submitBtn = document.getElementById("submitAttendanceBtn");
    const resultPanel = document.getElementById("attendanceResultPanel");

    const configEl = document.getElementById("attendanceConfig");
    const faceRequired = configEl?.dataset.faceEnabled === "true";
    const geoRequired = configEl?.dataset.geoEnabled === "true";
    const geoConfigured = configEl?.dataset.geoConfigured === "true";
    const campusLat = configEl?.dataset.campusLat ? parseFloat(configEl.dataset.campusLat) : null;
    const campusLon = configEl?.dataset.campusLon ? parseFloat(configEl.dataset.campusLon) : null;
    const campusRadius = configEl?.dataset.campusRadius ? parseFloat(configEl.dataset.campusRadius) : 250;

    function haversineMeters(lat1, lon1, lat2, lon2) {
        const R = 6371000;
        const toRad = (deg) => (deg * Math.PI) / 180;
        const dLat = toRad(lat2 - lat1);
        const dLon = toRad(lon2 - lon1);
        const a =
            Math.sin(dLat / 2) ** 2 +
            Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
        return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
    }

    let activeZone = {
        configured: geoConfigured,
        lat: campusLat,
        lon: campusLon,
        radius: campusRadius,
        maxAccuracy: null,
        name: "campus center",
    };

    let capturedFaceDataUrl = null;
    let studentLat = null;
    let studentLon = null;
    let studentAccuracy = null;
    let qrScannerInstance = null;
    let qrActive = false;

    function updateZonePreview() {
        if (zoneRadiusBadge && activeZone.radius) {
            zoneRadiusBadge.textContent = `Radius: ${Math.round(activeZone.radius)}m`;
        }
        if (zoneDescription) {
            const accNote = activeZone.maxAccuracy
                ? ` (max GPS accuracy ±${Math.round(activeZone.maxAccuracy)}m)`
                : "";
            zoneDescription.innerHTML = `Verify you are physically within <strong>${escapeHtml(activeZone.name)}</strong> (${Math.round(activeZone.radius)}m${accNote}).`;
        }
        if (studentLat !== null && studentLon !== null && activeZone.configured && activeZone.lat !== null && activeZone.lon !== null) {
            const dist = haversineMeters(studentLat, studentLon, activeZone.lat, activeZone.lon);
            const distRounded = dist.toFixed(1);
            const accRounded = studentAccuracy !== null ? Math.round(studentAccuracy) : 0;
            if (distanceDisplay) distanceDisplay.textContent = `${distRounded}m`;
            if (activeZone.maxAccuracy && studentAccuracy !== null && studentAccuracy > activeZone.maxAccuracy) {
                locationStatusEl.className = "small text-danger mt-2";
                locationStatusEl.textContent = `GPS accuracy (±${accRounded}m) is too low for ${activeZone.name} (required <= ±${Math.round(activeZone.maxAccuracy)}m). Move near a window or retry.`;
            } else if (dist <= activeZone.radius) {
                locationStatusEl.className = "small text-success mt-2";
                locationStatusEl.textContent = `Inside ${activeZone.name}: ${distRounded}m from center (limit ${Math.round(activeZone.radius)}m, accuracy ±${accRounded}m).`;
            } else {
                locationStatusEl.className = "small text-danger mt-2";
                locationStatusEl.textContent = `Outside ${activeZone.name}: ${distRounded}m from center (max allowed ${Math.round(activeZone.radius)}m, accuracy ±${accRounded}m).`;
            }
        }
    }

    const webcam = faceVideo ? new WebcamController(faceVideo, faceStatusEl) : null;

    // Step 1A: QR Scanner using Html5Qrcode (falls back cleanly to manual input if unavailable)
    async function stopQrScanner() {
        if (qrScannerInstance && qrActive) {
            try {
                await qrScannerInstance.stop();
                await qrScannerInstance.clear();
            } catch (_) {}
        }
        qrActive = false;
        if (qrReaderWrap) qrReaderWrap.classList.add("d-none");
        if (toggleQrBtn) {
            toggleQrBtn.innerHTML = '<i class="bi bi-qr-code-scan me-1"></i>Scan QR with Camera';
        }
    }

    if (toggleQrBtn) {
        toggleQrBtn.addEventListener("click", async () => {
            if (qrActive) {
                await stopQrScanner();
                return;
            }
            if (typeof Html5Qrcode === "undefined") {
                qrStatusEl.className = "small text-warning mt-2";
                qrStatusEl.textContent =
                    "QR scanner library could not load (possibly offline). Use the manual session code input below.";
                return;
            }
            // Stop face camera if running so devices don't lock each other
            if (webcam) webcam.stop();

            qrReaderWrap.classList.remove("d-none");
            qrStatusEl.className = "small text-muted mt-2";
            qrStatusEl.textContent = "Point your camera at the teacher's QR code...";
            toggleQrBtn.innerHTML = '<i class="bi bi-x-circle me-1"></i>Stop QR Scanner';

            try {
                qrScannerInstance = new Html5Qrcode("qrReader");
                await qrScannerInstance.start(
                    { facingMode: "environment" },
                    { fps: 10, qrbox: { width: 220, height: 220 } },
                    async (decodedText) => {
                        codeInput.value = decodedText.trim().toUpperCase();
                        qrStatusEl.className = "small text-success mt-2";
                        qrStatusEl.textContent = `Scanned code: ${codeInput.value}`;
                        await stopQrScanner();
                        validateCodeBtn.click();
                    },
                    () => {}
                );
                qrActive = true;
            } catch (err) {
                qrStatusEl.className = "small text-danger mt-2";
                qrStatusEl.textContent =
                    "Unable to open camera for QR scanning. Allow camera permission or enter the code manually below.";
                await stopQrScanner();
            }
        });
    }

    // Step 1A: Check Teacher Approval status when student selects a subject
    async function checkSelectedSubjectStatus() {
        if (!subjectSelect || !subjectStatusBox) return;
        const courseId = subjectSelect.value;
        if (!courseId) {
            subjectStatusBox.innerHTML = "";
            return;
        }
        subjectStatusBox.innerHTML =
            '<div class="small text-muted"><span class="spinner-border spinner-border-sm me-1"></span>Checking if teacher has allowed attendance...</div>';
        try {
            const res = await fetch(`/attendance/subject-status/${encodeURIComponent(courseId)}`);
            const data = await res.json();
            if (data.zone) {
                activeZone = {
                    configured: Boolean(data.zone.configured),
                    lat: data.zone.latitude,
                    lon: data.zone.longitude,
                    radius: data.zone.radius_meters || campusRadius,
                    maxAccuracy: data.zone.max_accuracy_meters || null,
                    name: data.zone.zone_name || "campus center",
                };
                updateZonePreview();
            }
            if (data.status === "active") {
                subjectStatusBox.innerHTML = `
                    <div class="alert alert-success py-2 px-3 small mb-0">
                        <i class="bi bi-check-circle-fill me-1"></i>${escapeHtml(data.message)}
                    </div>`;
            } else if (data.status === "marked") {
                subjectStatusBox.innerHTML = `
                    <div class="alert alert-info py-2 px-3 small mb-0">
                        <i class="bi bi-patch-check-fill me-1"></i>${escapeHtml(data.message)}
                    </div>`;
            } else {
                subjectStatusBox.innerHTML = `
                    <div class="alert alert-warning py-2 px-3 small mb-0">
                        <i class="bi bi-pause-circle-fill me-1"></i>${escapeHtml(data.message)}
                    </div>`;
            }
        } catch (_) {
            subjectStatusBox.innerHTML = "";
        }
    }

    if (subjectSelect) {
        subjectSelect.addEventListener("change", checkSelectedSubjectStatus);
        if (subjectSelect.value) {
            checkSelectedSubjectStatus();
        }
    }

    // Step 1B: Pre-validate session code
    if (validateCodeBtn) {
        validateCodeBtn.addEventListener("click", async () => {
            const courseId = subjectSelect ? subjectSelect.value : "";
            if (subjectSelect && !courseId) {
                codeStatusBox.innerHTML =
                    '<div class="alert alert-warning py-2 px-3 small mb-0">Please select your subject first before verifying the code.</div>';
                return;
            }
            const code = (codeInput.value || "").trim().toUpperCase();
            codeInput.value = code;
            if (!code) {
                codeStatusBox.innerHTML =
                    '<div class="alert alert-warning py-2 px-3 small mb-0">Please enter or scan a session code first.</div>';
                return;
            }
            codeStatusBox.innerHTML =
                '<div class="small text-muted"><span class="spinner-border spinner-border-sm me-1"></span>Checking session code...</div>';
            try {
                const res = await fetch("/attendance/validate-code", {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRF-Token": getCsrfToken(),
                    },
                    body: JSON.stringify({
                        session_code: code,
                        course_id: courseId ? parseInt(courseId, 10) : null,
                    }),
                });
                const data = await res.json();
                if (data.valid) {
                    const mins = Math.floor(data.remaining_seconds / 60);
                    const secs = data.remaining_seconds % 60;
                    codeStatusBox.innerHTML = `
                        <div class="alert alert-success py-2 px-3 small mb-0">
                            <i class="bi bi-check-circle-fill me-1"></i>
                            <strong>${escapeHtml(data.course_code)} — ${escapeHtml(data.course_name)}</strong> (${escapeHtml(data.session_title)})
                            <span class="ms-2 badge bg-success-subtle text-success">${mins}m ${secs}s left</span>
                        </div>`;
                } else {
                    codeStatusBox.innerHTML = `
                        <div class="alert alert-danger py-2 px-3 small mb-0">
                            <i class="bi bi-exclamation-triangle-fill me-1"></i>${escapeHtml(data.message)}
                        </div>`;
                }
            } catch (_) {
                codeStatusBox.innerHTML =
                    '<div class="alert alert-danger py-2 px-3 small mb-0">Network error while validating code.</div>';
            }
        });
    }

    // Step 2: Face Capture
    if (startFaceBtn && webcam) {
        startFaceBtn.addEventListener("click", async () => {
            await stopQrScanner();
            if (facePreview) facePreview.classList.add("d-none");
            if (faceVideo) faceVideo.classList.remove("d-none");
            const ok = await webcam.start();
            if (ok && captureFaceBtn) {
                captureFaceBtn.disabled = false;
            }
        });
    }

    if (captureFaceBtn && webcam) {
        captureFaceBtn.addEventListener("click", () => {
            const dataUrl = webcam.captureDataUrl();
            if (!dataUrl) return;
            capturedFaceDataUrl = dataUrl;
            webcam.stop();
            faceVideo.classList.add("d-none");
            facePreview.src = dataUrl;
            facePreview.classList.remove("d-none");
            retakeFaceBtn.classList.remove("d-none");
            captureFaceBtn.disabled = true;
            webcam.setStatus("Face photo captured and ready for verification.", "success");
        });
    }

    if (retakeFaceBtn && webcam) {
        retakeFaceBtn.addEventListener("click", async () => {
            capturedFaceDataUrl = null;
            facePreview.classList.add("d-none");
            faceVideo.classList.remove("d-none");
            retakeFaceBtn.classList.add("d-none");
            const ok = await webcam.start();
            if (ok) captureFaceBtn.disabled = false;
        });
    }

    // Step 3: Browser Geolocation
    if (getLocationBtn) {
        getLocationBtn.addEventListener("click", () => {
            if (!navigator.geolocation) {
                locationStatusEl.className = "small text-danger mt-2";
                locationStatusEl.textContent = "Geolocation is not supported by this browser.";
                return;
            }
            locationStatusEl.className = "small text-muted mt-2";
            locationStatusEl.innerHTML =
                '<span class="spinner-border spinner-border-sm me-1"></span>Requesting device location...';
            getLocationBtn.disabled = true;

            navigator.geolocation.getCurrentPosition(
                (pos) => {
                    studentLat = pos.coords.latitude;
                    studentLon = pos.coords.longitude;
                    studentAccuracy = typeof pos.coords.accuracy === "number" ? pos.coords.accuracy : null;
                    const acc = studentAccuracy !== null ? Math.round(studentAccuracy) : 0;
                    latDisplay.textContent = studentLat.toFixed(6);
                    lonDisplay.textContent = studentLon.toFixed(6);
                    if (accuracyDisplay) accuracyDisplay.textContent = `±${acc}m`;
                    if (activeZone.configured && activeZone.lat !== null && activeZone.lon !== null) {
                        updateZonePreview();
                    } else {
                        if (distanceDisplay) distanceDisplay.textContent = "Not set";
                        locationStatusEl.className = "small text-warning mt-2";
                        locationStatusEl.textContent = `Location captured (accuracy ±${acc}m), but classroom/campus coordinates are not configured yet.`;
                    }
                    getLocationBtn.disabled = false;
                },
                (err) => {
                    let msg = "Unable to obtain location.";
                    if (err.code === err.PERMISSION_DENIED) {
                        msg =
                            "Location permission denied. Allow location access in browser site settings (padlock icon) and click Detect Location again.";
                    } else if (err.code === err.POSITION_UNAVAILABLE) {
                        msg = "Location information is unavailable. Ensure GPS/Wi-Fi location services are enabled on your device.";
                    } else if (err.code === err.TIMEOUT) {
                        msg = "Location request timed out. Please retry.";
                    }
                    locationStatusEl.className = "small text-danger mt-2";
                    locationStatusEl.textContent = msg;
                    getLocationBtn.disabled = false;
                },
                { enableHighAccuracy: true, timeout: 12000, maximumAge: 0 }
            );
        });
    }

    // Step 4: Final Attendance Submission
    if (submitBtn) {
        submitBtn.addEventListener("click", async () => {
            const courseId = subjectSelect ? subjectSelect.value : "";
            if (subjectSelect && !courseId) {
                renderResult(false, "Please select the relevant subject in Step 1 first.", null);
                return;
            }
            const code = (codeInput.value || "").trim().toUpperCase();
            if (!code) {
                renderResult(false, "Please enter or scan an attendance session code first.", null);
                return;
            }
            if (faceRequired && !capturedFaceDataUrl) {
                renderResult(
                    false,
                    "Please capture your live face photo in Step 2 before submitting.",
                    null
                );
                return;
            }
            if (geoRequired && (studentLat === null || studentLon === null)) {
                renderResult(
                    false,
                    "Please click 'Detect My Location' in Step 3 before submitting.",
                    null
                );
                return;
            }

            submitBtn.disabled = true;
            const origText = submitBtn.innerHTML;
            submitBtn.innerHTML =
                '<span class="spinner-border spinner-border-sm me-2"></span>Verifying & Marking Attendance...';

            try {
                const res = await fetch("/attendance/submit", {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRF-Token": getCsrfToken(),
                    },
                    body: JSON.stringify({
                        course_id: courseId ? parseInt(courseId, 10) : null,
                        session_code: code,
                        face_image: capturedFaceDataUrl,
                        latitude: studentLat,
                        longitude: studentLon,
                        gps_accuracy: studentAccuracy,
                    }),
                });
                const data = await res.json();
                if (typeof data.distance_meters === "number" && distanceDisplay) {
                    distanceDisplay.textContent = `${data.distance_meters.toFixed(1)}m`;
                }
                renderResult(data.success, data.message, data.checks, data.record);
            } catch (_) {
                renderResult(
                    false,
                    "Could not reach server to submit attendance. Please check your connection.",
                    null
                );
            } finally {
                submitBtn.disabled = false;
                submitBtn.innerHTML = origText;
            }
        });
    }

    function renderResult(success, message, checks, record) {
        if (!resultPanel) return;
        resultPanel.classList.remove("d-none");

        const labels = {
            session: "Dynamic QR & Time Window",
            enrollment: "Subject Enrollment",
            duplicate: "Duplicate Prevention",
            face: "Face Verification",
            geofence: "Classroom / Campus Geofence",
            anti_proxy: "Anti-Proxy Protection",
        };

        let checksHtml = "";
        if (checks) {
            checksHtml = '<ul class="list-group list-group-flush mt-3 rounded-3 border">';
            for (const [key, label] of Object.entries(labels)) {
                const item = checks[key];
                if (!item || !item.detail) continue;
                const icon = item.passed
                    ? '<i class="bi bi-check-circle-fill text-success me-2"></i>'
                    : '<i class="bi bi-x-circle-fill text-danger me-2"></i>';
                checksHtml += `
                    <li class="list-group-item d-flex align-items-start gap-2 small">
                        ${icon}
                        <div><strong>${escapeHtml(label)}:</strong> ${escapeHtml(item.detail)}</div>
                    </li>`;
            }
            checksHtml += "</ul>";
        }

        const extraRecord =
            success && record
                ? `<div class="mt-3 small text-muted">
                       Recorded at <strong>${escapeHtml(record.marked_at)}</strong> &bull;
                       <a href="/student/my-attendance" class="fw-semibold">View My Attendance History</a>
                   </div>`
                : "";

        resultPanel.innerHTML = `
            <div class="alert ${success ? "alert-success" : "alert-danger"} border-0 shadow-sm mb-0">
                <div class="d-flex align-items-center gap-2 fw-semibold fs-6">
                    <i class="bi ${success ? "bi-patch-check-fill" : "bi-shield-exclamation"} fs-5"></i>
                    <span>${escapeHtml(message)}</span>
                </div>
                ${checksHtml}
                ${extraRecord}
            </div>`;
        resultPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }

    // Auto-check prefilled code if opened from Student Dashboard active session link
    if (codeInput && codeInput.value.trim()) {
        validateCodeBtn.click();
    }

    window.addEventListener("beforeunload", () => {
        if (webcam) webcam.stop();
        stopQrScanner();
    });
});
