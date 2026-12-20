/**
 * Reusable browser webcam controller with graceful permission handling.
 */
class WebcamController {
    constructor(videoEl, statusEl) {
        this.videoEl = videoEl;
        this.statusEl = statusEl;
        this.stream = null;
    }

    setStatus(msg, level = "muted") {
        if (!this.statusEl) return;
        const map = {
            muted: "text-muted",
            success: "text-success",
            warning: "text-warning",
            danger: "text-danger",
        };
        this.statusEl.className = `small mt-2 ${map[level] || "text-muted"}`;
        this.statusEl.textContent = msg;
    }

    async start() {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            this.setStatus(
                "Camera API unavailable. Please open this site on localhost or HTTPS using a modern browser.",
                "danger"
            );
            return false;
        }
        try {
            this.stop();
            this.stream = await navigator.mediaDevices.getUserMedia({
                video: {
                    facingMode: "user",
                    width: { ideal: 640 },
                    height: { ideal: 480 },
                },
                audio: false,
            });
            this.videoEl.srcObject = this.stream;
            await this.videoEl.play();
            this.setStatus("Camera active. Center your face inside the oval guide in good lighting.", "success");
            return true;
        } catch (err) {
            let reason = "Could not access camera.";
            if (err.name === "NotAllowedError" || err.name === "PermissionDeniedError") {
                reason =
                    "Camera permission denied. Click the camera/lock icon in your browser address bar to allow camera access, then retry.";
            } else if (err.name === "NotFoundError") {
                reason = "No webcam device found on this machine.";
            } else if (err.name === "NotReadableError") {
                reason = "Camera is currently in use by another application or tab.";
            }
            this.setStatus(reason, "danger");
            return false;
        }
    }

    captureDataUrl(quality = 0.88) {
        if (!this.stream || !this.videoEl.videoWidth) {
            this.setStatus("Please start the camera first before capturing.", "warning");
            return null;
        }
        const canvas = document.createElement("canvas");
        canvas.width = this.videoEl.videoWidth;
        canvas.height = this.videoEl.videoHeight;
        const ctx = canvas.getContext("2d");
        ctx.drawImage(this.videoEl, 0, 0, canvas.width, canvas.height);
        return canvas.toDataURL("image/jpeg", quality);
    }

    stop() {
        if (this.stream) {
            this.stream.getTracks().forEach((t) => t.stop());
            this.stream = null;
        }
        if (this.videoEl) {
            this.videoEl.srcObject = null;
        }
    }
}
