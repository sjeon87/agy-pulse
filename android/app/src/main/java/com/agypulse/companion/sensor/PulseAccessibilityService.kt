package com.agypulse.companion.sensor

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Path
import android.graphics.Rect
import android.hardware.display.DisplayManager
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.util.Base64
import android.util.DisplayMetrics
import android.view.Display
import android.view.Surface
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import com.agypulse.companion.AgyPulseApp
import com.agypulse.companion.action.ActionResult
import com.agypulse.companion.action.MatchedUiNode
import com.agypulse.companion.action.ScreenInteractionController
import com.agypulse.companion.action.ScreenMetrics
import com.agypulse.companion.action.TouchPoint
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.io.ByteArrayOutputStream
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference
import kotlin.coroutines.resume
import kotlin.math.max
import kotlin.math.roundToInt

class PulseAccessibilityService : AccessibilityService() {

    @Volatile
    private var lastWindowPackage: String? = null

    private val lastCaptureCompletedMs = AtomicLong(0L)

    override fun onServiceConnected() {
        super.onServiceConnected()
        instanceRef.set(this)
        (application as? AgyPulseApp)?.onAccessibilityServiceStateChanged(true)
    }

    override fun onUnbind(intent: Intent?): Boolean {
        instanceRef.compareAndSet(this, null)
        (application as? AgyPulseApp)?.onAccessibilityServiceStateChanged(false)
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        instanceRef.compareAndSet(this, null)
        (application as? AgyPulseApp)?.onAccessibilityServiceStateChanged(false)
        super.onDestroy()
    }

    override fun onInterrupt() {
        // No continuous feedback stream to interrupt.
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event == null) return
        if (event.eventType == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) {
            val pkg = event.packageName?.toString()?.trim().orEmpty()
            if (pkg.isNotEmpty() && pkg != SYSTEM_UI_PACKAGE) {
                lastWindowPackage = pkg
            }
        }
    }

    internal fun activeForegroundPackageInternal(): String? {
        val visible = visibleApplicationPackagesInternal()
        if (visible.isNotEmpty()) return visible.first()
        val rootPkg = runCatching { rootInActiveWindow?.packageName?.toString()?.trim() }.getOrNull()
        if (!rootPkg.isNullOrEmpty()) return rootPkg
        return lastWindowPackage
    }

    internal fun visibleApplicationPackagesInternal(): List<String> {
        val ordered = LinkedHashSet<String>()
        val root = runCatching { rootInActiveWindow }.getOrNull()
        val rootPkg = root?.packageName?.toString()?.trim().orEmpty()
        if (rootPkg.isNotEmpty() && rootPkg != SYSTEM_UI_PACKAGE) {
            ordered.add(rootPkg)
        }
        recycleCompat(root)

        val wins = runCatching { windows }.getOrNull().orEmpty()
        val appWindows = wins
            .filter { it.type == AccessibilityWindowInfo.TYPE_APPLICATION }
            .sortedWith(
                compareByDescending<AccessibilityWindowInfo> { it.isFocused }
                    .thenByDescending { it.isActive },
            )
        for (win in appWindows) {
            val wRoot = runCatching { win.root }.getOrNull()
            val pkg = wRoot?.packageName?.toString()?.trim().orEmpty()
            if (pkg.isNotEmpty()) {
                ordered.add(pkg)
            }
            recycleCompat(wRoot)
        }
        if (ordered.isEmpty() && rootPkg.isNotEmpty()) {
            ordered.add(rootPkg)
        }
        return ordered.toList()
    }

    internal fun screenMetricsInternal(): ScreenMetrics = computeScreenMetrics(this)

    internal suspend fun captureScreenInternal(
        format: String,
        quality: Int,
        maxDimension: Int,
        displayId: Int,
    ): ActionResult {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            return ActionResult.Failure(
                errorCode = "UNSUPPORTED",
                message = "Screen capture via AccessibilityService requires Android 11 (API 30) or higher",
            )
        }

        // Android throttles takeScreenshot to ~1 call per second. Wait out any short gap proactively.
        val sincePrev = System.currentTimeMillis() - lastCaptureCompletedMs.get()
        if (sincePrev in 0 until MIN_SCREENSHOT_INTERVAL_MS) {
            delay(MIN_SCREENSHOT_INTERVAL_MS - sincePrev)
        }

        var attempt = 0
        while (true) {
            attempt += 1
            val rawCapture = try {
                withTimeout(12_000L) {
                    takeScreenshotOnce(displayId)
                }
            } catch (e: Exception) {
                return ActionResult.Failure("EXECUTION_FAILED", e.message ?: "Screenshot timed out")
            }

            when (rawCapture) {
                is RawScreenshotOutcome.Success -> {
                    lastCaptureCompletedMs.set(System.currentTimeMillis())
                    return encodeCapturedBitmap(
                        bitmap = rawCapture.bitmap,
                        format = format,
                        quality = quality,
                        maxDimension = maxDimension,
                    )
                }

                is RawScreenshotOutcome.Failure -> {
                    if (rawCapture.errorCode == ERROR_TAKE_SCREENSHOT_INTERVAL_TIME_SHORT && attempt < 2) {
                        delay(1_100L)
                        continue
                    }
                    val (stdCode, reason) = mapScreenshotError(rawCapture.errorCode)
                    return ActionResult.Failure(stdCode, reason)
                }
            }
        }
    }

    private sealed interface RawScreenshotOutcome {
        data class Success(val bitmap: Bitmap) : RawScreenshotOutcome
        data class Failure(val errorCode: Int) : RawScreenshotOutcome
    }

    private suspend fun takeScreenshotOnce(displayId: Int): RawScreenshotOutcome {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            return RawScreenshotOutcome.Failure(ERROR_TAKE_SCREENSHOT_INTERNAL_ERROR)
        }
        return suspendCancellableCoroutine { cont ->
            try {
                takeScreenshot(
                    displayId,
                    mainExecutor,
                    object : TakeScreenshotCallback {
                        override fun onSuccess(screenshot: ScreenshotResult) {
                            val hardwareBuffer = screenshot.hardwareBuffer
                            val softBitmap = try {
                                val hwBitmap = Bitmap.wrapHardwareBuffer(hardwareBuffer, screenshot.colorSpace)
                                try {
                                    hwBitmap?.copy(Bitmap.Config.ARGB_8888, false)
                                } finally {
                                    hwBitmap?.recycle()
                                }
                            } catch (_: Exception) {
                                null
                            } finally {
                                runCatching { hardwareBuffer.close() }
                            }

                            if (!cont.isActive) {
                                softBitmap?.recycle()
                                return
                            }
                            if (softBitmap == null) {
                                cont.resume(RawScreenshotOutcome.Failure(ERROR_TAKE_SCREENSHOT_INTERNAL_ERROR))
                            } else {
                                cont.resume(RawScreenshotOutcome.Success(softBitmap))
                            }
                        }

                        override fun onFailure(errorCode: Int) {
                            if (cont.isActive) {
                                cont.resume(RawScreenshotOutcome.Failure(errorCode))
                            }
                        }
                    },
                )
            } catch (_: SecurityException) {
                if (cont.isActive) {
                    cont.resume(RawScreenshotOutcome.Failure(ERROR_TAKE_SCREENSHOT_NO_ACCESSIBILITY_ACCESS))
                }
            } catch (_: Exception) {
                if (cont.isActive) {
                    cont.resume(RawScreenshotOutcome.Failure(ERROR_TAKE_SCREENSHOT_INTERNAL_ERROR))
                }
            }
        }
    }

    private suspend fun encodeCapturedBitmap(
        bitmap: Bitmap,
        format: String,
        quality: Int,
        maxDimension: Int,
    ): ActionResult = withContext(Dispatchers.Default) {
        val metrics = screenMetricsInternal()
        val fgPkg = activeForegroundPackageInternal().orEmpty()
        var scaled: Bitmap? = null
        try {
            val origW = bitmap.width
            val origH = bitmap.height
            val targetBitmap = if (maxDimension > 0 && max(origW, origH) > maxDimension) {
                val ratio = maxDimension.toFloat() / max(origW, origH).toFloat()
                val newW = (origW * ratio).roundToInt().coerceAtLeast(1)
                val newH = (origH * ratio).roundToInt().coerceAtLeast(1)
                Bitmap.createScaledBitmap(bitmap, newW, newH, true).also { scaled = it }
            } else {
                bitmap
            }

            val normFmt = format.trim().lowercase()
            val (compressFormat, mimeType, outExt) = when (normFmt) {
                "png" -> Triple(Bitmap.CompressFormat.PNG, "image/png", "png")
                "webp" -> {
                    val fmt = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                        Bitmap.CompressFormat.WEBP_LOSSY
                    } else {
                        @Suppress("DEPRECATION")
                        Bitmap.CompressFormat.WEBP
                    }
                    Triple(fmt, "image/webp", "webp")
                }
                else -> Triple(Bitmap.CompressFormat.JPEG, "image/jpeg", "jpeg")
            }

            val clampedQuality = quality.coerceIn(10, 100)
            val baos = ByteArrayOutputStream()
            val compressedOk = targetBitmap.compress(compressFormat, clampedQuality, baos)
            if (!compressedOk) {
                return@withContext ActionResult.Failure("EXECUTION_FAILED", "Failed to encode screenshot bitmap")
            }
            val bytes = baos.toByteArray()
            val b64 = Base64.encodeToString(bytes, Base64.NO_WRAP)

            val imgW = targetBitmap.width
            val imgH = targetBitmap.height
            val screenW = if (metrics.width > 0) metrics.width else origW
            val screenH = if (metrics.height > 0) metrics.height else origH
            val scaleX = if (imgW > 0) screenW.toDouble() / imgW.toDouble() else 1.0
            val scaleY = if (imgH > 0) screenH.toDouble() / imgH.toDouble() else 1.0

            ActionResult.Success(
                buildJsonObject {
                    put("format", outExt)
                    put("mime_type", mimeType)
                    put("screen_width", screenW)
                    put("screen_height", screenH)
                    put("capture_width", origW)
                    put("capture_height", origH)
                    put("image_width", imgW)
                    put("image_height", imgH)
                    put("scale_x", (scaleX * 10000.0).roundToInt() / 10000.0)
                    put("scale_y", (scaleY * 10000.0).roundToInt() / 10000.0)
                    put("rotation", metrics.rotationDegrees)
                    put("foreground_package", fgPkg)
                    put("byte_size", bytes.size)
                    put("timestamp_ms", System.currentTimeMillis())
                    put("image_base64", b64)
                },
            )
        } finally {
            if (scaled != null && scaled !== bitmap) {
                scaled?.recycle()
            }
            bitmap.recycle()
        }
    }

    internal suspend fun dumpUiTreeInternal(
        interactiveOnly: Boolean,
        includeInvisible: Boolean,
        maxDepth: Int,
        maxNodes: Int,
        query: String?,
        allWindows: Boolean,
    ): ActionResult = withContext(Dispatchers.Main) {
        val metrics = screenMetricsInternal()
        val fgPkg = activeForegroundPackageInternal().orEmpty()
        val queryLower = query?.trim()?.lowercase()?.ifEmpty { null }

        val roots = mutableListOf<AccessibilityNodeInfo>()
        if (allWindows) {
            val wins = runCatching { windows }.getOrNull().orEmpty()
                .sortedWith(
                    compareByDescending<AccessibilityWindowInfo> { it.isFocused }
                        .thenByDescending { it.isActive },
                )
            for (win in wins) {
                val r = runCatching { win.root }.getOrNull()
                if (r != null) roots.add(r)
            }
        }
        if (roots.isEmpty()) {
            val activeRoot = runCatching { rootInActiveWindow }.getOrNull()
            if (activeRoot != null) roots.add(activeRoot)
        }

        if (roots.isEmpty()) {
            return@withContext ActionResult.Failure(
                errorCode = "NOT_FOUND",
                message = "No active accessibility window content is currently available",
            )
        }

        val collected = mutableListOf<JsonObject>()
        var truncated = false
        var nextIndex = 0
        val rect = Rect()

        fun visit(node: AccessibilityNodeInfo, depth: Int) {
            if (depth > maxDepth) return
            if (collected.size >= maxNodes) {
                truncated = true
                return
            }

            val visible = node.isVisibleToUser
            if (!visible && !includeInvisible) {
                return
            }

            val isPassword = node.isPassword
            val rawText = if (isPassword) {
                if (node.text.isNullOrEmpty()) "" else "••••"
            } else {
                node.text?.toString().orEmpty().trim()
            }
            val contentDesc = node.contentDescription?.toString().orEmpty().trim()
            val hint = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                node.hintText?.toString().orEmpty().trim()
            } else {
                ""
            }
            val viewId = node.viewIdResourceName.orEmpty().trim()
            val fullClass = node.className?.toString().orEmpty()
            val shortClass = fullClass.substringAfterLast('.')
            val pkg = node.packageName?.toString().orEmpty()

            node.getBoundsInScreen(rect)
            val hasArea = rect.width() > 0 && rect.height() > 0

            val interactive = node.isClickable ||
                node.isLongClickable ||
                node.isScrollable ||
                node.isEditable ||
                node.isCheckable ||
                node.isFocusable
            val hasText = rawText.isNotEmpty() || contentDesc.isNotEmpty() || hint.isNotEmpty()

            val matchesQuery = queryLower == null ||
                rawText.lowercase().contains(queryLower) ||
                contentDesc.lowercase().contains(queryLower) ||
                hint.lowercase().contains(queryLower) ||
                viewId.lowercase().contains(queryLower) ||
                shortClass.lowercase().contains(queryLower)

            val shouldInclude = hasArea && matchesQuery && when {
                queryLower != null -> true
                interactiveOnly -> interactive || hasText
                else -> interactive || hasText || viewId.isNotEmpty()
            }

            if (shouldInclude) {
                val idx = nextIndex++
                val cx = (rect.left + rect.right) / 2
                val cy = (rect.top + rect.bottom) / 2
                collected.add(
                    buildJsonObject {
                        put("index", idx)
                        put("depth", depth)
                        if (shortClass.isNotEmpty()) put("class", shortClass)
                        if (pkg.isNotEmpty() && pkg != fgPkg) put("package", pkg)
                        if (viewId.isNotEmpty()) put("view_id", viewId)
                        if (rawText.isNotEmpty()) put("text", rawText.take(300))
                        if (contentDesc.isNotEmpty()) put("content_desc", contentDesc.take(300))
                        if (hint.isNotEmpty()) put("hint", hint.take(200))
                        put(
                            "bounds",
                            buildJsonArray {
                                add(kotlinx.serialization.json.JsonPrimitive(rect.left))
                                add(kotlinx.serialization.json.JsonPrimitive(rect.top))
                                add(kotlinx.serialization.json.JsonPrimitive(rect.right))
                                add(kotlinx.serialization.json.JsonPrimitive(rect.bottom))
                            },
                        )
                        put(
                            "center",
                            buildJsonArray {
                                add(kotlinx.serialization.json.JsonPrimitive(cx))
                                add(kotlinx.serialization.json.JsonPrimitive(cy))
                            },
                        )
                        if (node.isClickable) put("clickable", true)
                        if (node.isLongClickable) put("long_clickable", true)
                        if (node.isScrollable) put("scrollable", true)
                        if (node.isEditable) put("editable", true)
                        if (node.isCheckable) put("checkable", true)
                        if (node.isChecked) put("checked", true)
                        if (node.isFocused) put("focused", true)
                        if (node.isSelected) put("selected", true)
                        if (!node.isEnabled) put("enabled", false)
                        if (isPassword) put("password", true)
                    },
                )
            }

            val childCount = node.childCount
            for (i in 0 until childCount) {
                if (collected.size >= maxNodes) {
                    truncated = true
                    break
                }
                val child = runCatching { node.getChild(i) }.getOrNull() ?: continue
                try {
                    visit(child, depth + 1)
                } finally {
                    recycleCompat(child)
                }
            }
        }

        try {
            for (r in roots) {
                if (collected.size >= maxNodes) {
                    truncated = true
                    break
                }
                visit(r, 0)
            }
        } finally {
            roots.forEach { recycleCompat(it) }
        }

        ActionResult.Success(
            buildJsonObject {
                put("foreground_package", fgPkg)
                put("screen_width", metrics.width)
                put("screen_height", metrics.height)
                put("node_count", collected.size)
                put("truncated", truncated)
                put(
                    "nodes",
                    buildJsonArray {
                        collected.forEach { add(it) }
                    },
                )
            },
        )
    }

    internal suspend fun findNodeInternal(
        text: String?,
        contentDesc: String?,
        viewId: String?,
        occurrence: Int,
    ): MatchedUiNode? = withContext(Dispatchers.Main) {
        val root = runCatching { rootInActiveWindow }.getOrNull() ?: return@withContext null
        val wantText = text?.trim()?.ifEmpty { null }
        val wantDesc = contentDesc?.trim()?.ifEmpty { null }
        val wantId = viewId?.trim()?.ifEmpty { null }
        val matches = mutableListOf<MatchedUiNode>()
        val rect = Rect()

        fun visit(node: AccessibilityNodeInfo, depth: Int) {
            if (depth > 35) return
            if (!node.isVisibleToUser) return

            val nodeText = if (node.isPassword) "" else node.text?.toString().orEmpty().trim()
            val nodeDesc = node.contentDescription?.toString().orEmpty().trim()
            val nodeId = node.viewIdResourceName.orEmpty().trim()

            val idOk = wantId == null ||
                nodeId.equals(wantId, ignoreCase = true) ||
                nodeId.endsWith(":id/$wantId", ignoreCase = true)
            val textOk = wantText == null || nodeText.contains(wantText, ignoreCase = true)
            val descOk = wantDesc == null || nodeDesc.contains(wantDesc, ignoreCase = true)

            if (idOk && textOk && descOk) {
                node.getBoundsInScreen(rect)
                if (rect.width() > 0 && rect.height() > 0) {
                    matches.add(
                        MatchedUiNode(
                            className = node.className?.toString().orEmpty().substringAfterLast('.'),
                            viewId = nodeId,
                            text = nodeText.take(160),
                            contentDesc = nodeDesc.take(160),
                            left = rect.left,
                            top = rect.top,
                            right = rect.right,
                            bottom = rect.bottom,
                        ),
                    )
                }
            }

            for (i in 0 until node.childCount) {
                val child = runCatching { node.getChild(i) }.getOrNull() ?: continue
                try {
                    visit(child, depth + 1)
                } finally {
                    recycleCompat(child)
                }
            }
        }

        try {
            visit(root, 0)
        } finally {
            recycleCompat(root)
        }

        if (matches.isEmpty()) return@withContext null
        // Prefer exact text/desc matches first when caller specified text or content_desc
        val sorted = matches.sortedWith(
            compareByDescending<MatchedUiNode> { m ->
                (wantText != null && m.text.equals(wantText, ignoreCase = true)) ||
                    (wantDesc != null && m.contentDesc.equals(wantDesc, ignoreCase = true))
            },
        )
        sorted.getOrNull(occurrence.coerceAtLeast(0))
    }

    internal suspend fun tapInternal(
        x: Float,
        y: Float,
        durationMs: Long,
        count: Int,
    ): ActionResult {
        val metrics = screenMetricsInternal()
        val safeX = x.coerceIn(0f, (metrics.width - 1).coerceAtLeast(1).toFloat())
        val safeY = y.coerceIn(0f, (metrics.height - 1).coerceAtLeast(1).toFloat())
        val dur = durationMs.coerceIn(20L, 5_000L)
        val taps = count.coerceIn(1, 3)

        for (i in 0 until taps) {
            val path = Path().apply { moveTo(safeX, safeY) }
            val stroke = GestureDescription.StrokeDescription(path, 0L, dur)
            val ok = dispatchStrokeGesture(stroke, timeoutMs = dur + 4_000L)
            if (!ok) {
                return ActionResult.Failure(
                    errorCode = "EXECUTION_FAILED",
                    message = "Tap gesture #${i + 1} was cancelled or rejected by Android",
                )
            }
            if (i < taps - 1) {
                delay(70L)
            }
        }

        return ActionResult.Success(
            buildJsonObject {
                put("tapped", true)
                put("x", safeX.roundToInt())
                put("y", safeY.roundToInt())
                put("duration_ms", dur)
                put("count", taps)
                put("screen_width", metrics.width)
                put("screen_height", metrics.height)
                put("foreground_package", activeForegroundPackageInternal().orEmpty())
            },
        )
    }

    internal suspend fun swipeInternal(
        points: List<TouchPoint>,
        durationMs: Long,
        holdStartMs: Long,
    ): ActionResult {
        if (points.size < 2) {
            return ActionResult.Failure("INVALID_PARAMS", "Swipe requires at least 2 points")
        }
        val metrics = screenMetricsInternal()
        val maxX = (metrics.width - 1).coerceAtLeast(1).toFloat()
        val maxY = (metrics.height - 1).coerceAtLeast(1).toFloat()
        val clamped = points.map { pt ->
            TouchPoint(pt.x.coerceIn(0f, maxX), pt.y.coerceIn(0f, maxY))
        }
        val moveDur = durationMs.coerceIn(50L, 5_000L)
        val holdDur = holdStartMs.coerceIn(0L, 2_500L)

        val movePath = Path().apply {
            moveTo(clamped.first().x, clamped.first().y)
            for (i in 1 until clamped.size) {
                lineTo(clamped[i].x, clamped[i].y)
            }
        }

        val ok = if (holdDur > 0L) {
            // Long-press and drag using continued StrokeDescription (API 26+).
            val holdPath = Path().apply { moveTo(clamped.first().x, clamped.first().y) }
            val holdStroke = GestureDescription.StrokeDescription(holdPath, 0L, holdDur, true)
            val holdOk = dispatchStrokeGesture(holdStroke, timeoutMs = holdDur + 4_000L)
            if (!holdOk) {
                false
            } else {
                val dragStroke = holdStroke.continueStroke(movePath, 0L, moveDur, false)
                dispatchStrokeGesture(dragStroke, timeoutMs = moveDur + 4_000L)
            }
        } else {
            val stroke = GestureDescription.StrokeDescription(movePath, 0L, moveDur)
            dispatchStrokeGesture(stroke, timeoutMs = moveDur + 4_000L)
        }

        if (!ok) {
            return ActionResult.Failure(
                errorCode = "EXECUTION_FAILED",
                message = "Swipe/drag gesture was cancelled or rejected by Android",
            )
        }

        return ActionResult.Success(
            buildJsonObject {
                put("swiped", true)
                put("start_x", clamped.first().x.roundToInt())
                put("start_y", clamped.first().y.roundToInt())
                put("end_x", clamped.last().x.roundToInt())
                put("end_y", clamped.last().y.roundToInt())
                put("point_count", clamped.size)
                put("hold_start_ms", holdDur)
                put("duration_ms", moveDur)
                put("screen_width", metrics.width)
                put("screen_height", metrics.height)
                put("foreground_package", activeForegroundPackageInternal().orEmpty())
            },
        )
    }

    internal suspend fun inputTextInternal(
        text: String,
        clear: Boolean,
        append: Boolean,
        submit: Boolean,
        viewId: String?,
        textMatch: String?,
        hint: String?,
        x: Float?,
        y: Float?,
    ): ActionResult {
        if (x != null && y != null) {
            val tapRes = tapInternal(x, y, durationMs = 70L, count = 1)
            if (tapRes is ActionResult.Failure) return tapRes
            delay(220L)
        }

        return withContext(Dispatchers.Main) {
            val root = runCatching { rootInActiveWindow }.getOrNull()
                ?: return@withContext ActionResult.Failure("NOT_FOUND", "No active window available for text input")

            val target = findEditableTarget(root, viewId, textMatch, hint)
            if (target == null) {
                recycleCompat(root)
                return@withContext ActionResult.Failure(
                    errorCode = "NOT_FOUND",
                    message = "No focused or matching editable text field found on screen",
                )
            }

            try {
                if (!target.isFocused) {
                    target.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
                    target.performAction(AccessibilityNodeInfo.ACTION_CLICK)
                }

                val isPassword = target.isPassword
                val existing = if (append && !clear && !isPassword) {
                    val showingHint = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && target.isShowingHintText
                    if (showingHint) "" else target.text?.toString().orEmpty()
                } else {
                    ""
                }

                val finalText = when {
                    clear && text.isEmpty() -> ""
                    append && !clear -> existing + text
                    else -> text
                }

                val args = Bundle().apply {
                    putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, finalText)
                }
                val applied = target.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
                if (!applied) {
                    return@withContext ActionResult.Failure(
                        errorCode = "EXECUTION_FAILED",
                        message = "Target field rejected ACTION_SET_TEXT",
                    )
                }

                var submitted = false
                if (submit && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    submitted = target.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)
                }

                ActionResult.Success(
                    buildJsonObject {
                        put("input_applied", true)
                        put("length", finalText.length)
                        put("append", append && !clear)
                        put("cleared", clear)
                        put("submitted", submitted)
                        put("is_password", isPassword)
                        put("view_id", target.viewIdResourceName.orEmpty())
                        put("foreground_package", activeForegroundPackageInternal().orEmpty())
                    },
                )
            } finally {
                if (target !== root) recycleCompat(target)
                recycleCompat(root)
            }
        }
    }

    private fun findEditableTarget(
        root: AccessibilityNodeInfo,
        viewId: String?,
        textMatch: String?,
        hint: String?,
    ): AccessibilityNodeInfo? {
        val wantId = viewId?.trim()?.ifEmpty { null }
        val wantText = textMatch?.trim()?.ifEmpty { null }
        val wantHint = hint?.trim()?.ifEmpty { null }

        // 1. Explicit selector match
        if (wantId != null || wantText != null || wantHint != null) {
            val found = dfsFindNode(root) { node ->
                if (!node.isVisibleToUser || !node.isEnabled) return@dfsFindNode false
                val nodeId = node.viewIdResourceName.orEmpty()
                val nodeText = if (node.isPassword) "" else node.text?.toString().orEmpty()
                val nodeHint = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    node.hintText?.toString().orEmpty()
                } else {
                    ""
                }
                val idOk = wantId == null ||
                    nodeId.equals(wantId, ignoreCase = true) ||
                    nodeId.endsWith(":id/$wantId", ignoreCase = true)
                val textOk = wantText == null || nodeText.contains(wantText, ignoreCase = true)
                val hintOk = wantHint == null || nodeHint.contains(wantHint, ignoreCase = true)
                idOk && textOk && hintOk && isEditableCandidate(node)
            }
            if (found != null) return found
        }

        // 2. Currently input-focused editable node
        val focused = runCatching { root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT) }.getOrNull()
        if (focused != null) {
            if (isEditableCandidate(focused)) return focused
            recycleCompat(focused)
        }

        // 3. First visible enabled editable node in active window
        return dfsFindNode(root) { node ->
            node.isVisibleToUser && node.isEnabled && isEditableCandidate(node)
        }
    }

    private fun isEditableCandidate(node: AccessibilityNodeInfo): Boolean {
        if (node.isEditable) return true
        val cls = node.className?.toString().orEmpty()
        if (cls.endsWith("EditText")) return true
        return node.actionList.any { it.id == AccessibilityNodeInfo.ACTION_SET_TEXT }
    }

    private fun dfsFindNode(
        root: AccessibilityNodeInfo,
        predicate: (AccessibilityNodeInfo) -> Boolean,
    ): AccessibilityNodeInfo? {
        fun visit(node: AccessibilityNodeInfo, depth: Int): AccessibilityNodeInfo? {
            if (depth > 35) return null
            if (predicate(node)) return node
            for (i in 0 until node.childCount) {
                val child = runCatching { node.getChild(i) }.getOrNull() ?: continue
                val hit = visit(child, depth + 1)
                if (hit != null) {
                    if (hit !== child) recycleCompat(child)
                    return hit
                }
                recycleCompat(child)
            }
            return null
        }
        return visit(root, 0)
    }

    internal suspend fun performGlobalKeyInternal(key: String): ActionResult = withContext(Dispatchers.Main) {
        val norm = key.trim().lowercase()
        val actionId: Int? = when (norm) {
            "back" -> GLOBAL_ACTION_BACK
            "home" -> GLOBAL_ACTION_HOME
            "recents", "overview" -> GLOBAL_ACTION_RECENTS
            "notifications" -> GLOBAL_ACTION_NOTIFICATIONS
            "quick_settings" -> GLOBAL_ACTION_QUICK_SETTINGS
            "power_dialog" -> GLOBAL_ACTION_POWER_DIALOG
            "lock_screen" -> if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) GLOBAL_ACTION_LOCK_SCREEN else null
            "dismiss_notification_shade" ->
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) GLOBAL_ACTION_DISMISS_NOTIFICATION_SHADE else null
            else -> return@withContext ActionResult.Failure(
                errorCode = "INVALID_PARAMS",
                message = "Unsupported key '$key'. Supported: back, home, recents, notifications, quick_settings, power_dialog, lock_screen, dismiss_notification_shade",
            )
        }

        if (actionId == null) {
            return@withContext ActionResult.Failure(
                errorCode = "UNSUPPORTED",
                message = "Key '$norm' requires a newer Android version (SDK ${Build.VERSION.SDK_INT})",
            )
        }

        val ok = performGlobalAction(actionId)
        if (!ok) {
            return@withContext ActionResult.Failure(
                errorCode = "EXECUTION_FAILED",
                message = "Android rejected global action '$norm'",
            )
        }

        ActionResult.Success(
            buildJsonObject {
                put("key", norm)
                put("performed", true)
            },
        )
    }

    private suspend fun dispatchStrokeGesture(
        stroke: GestureDescription.StrokeDescription,
        timeoutMs: Long,
    ): Boolean = withTimeout(timeoutMs) {
        withContext(Dispatchers.Main) {
            val gesture = GestureDescription.Builder()
                .addStroke(stroke)
                .build()
            suspendCancellableCoroutine { cont ->
                val accepted = try {
                    dispatchGesture(
                        gesture,
                        object : GestureResultCallback() {
                            override fun onCompleted(gestureDescription: GestureDescription?) {
                                if (cont.isActive) cont.resume(true)
                            }

                            override fun onCancelled(gestureDescription: GestureDescription?) {
                                if (cont.isActive) cont.resume(false)
                            }
                        },
                        null,
                    )
                } catch (_: Exception) {
                    false
                }
                if (!accepted && cont.isActive) {
                    cont.resume(false)
                }
            }
        }
    }

    private fun mapScreenshotError(code: Int): Pair<String, String> = when (code) {
        ERROR_TAKE_SCREENSHOT_NO_ACCESSIBILITY_ACCESS ->
            "PERMISSION_DENIED" to "Accessibility screenshot permission is not granted"
        ERROR_TAKE_SCREENSHOT_INTERVAL_TIME_SHORT ->
            "RATE_LIMITED" to "Screenshot interval too short; wait ~1 second and retry"
        ERROR_TAKE_SCREENSHOT_INVALID_DISPLAY ->
            "INVALID_PARAMS" to "Invalid display_id for screenshot"
        ERROR_TAKE_SCREENSHOT_INVALID_WINDOW ->
            "EXECUTION_FAILED" to "Active window is unavailable for screenshot"
        6 -> // ERROR_TAKE_SCREENSHOT_SECURE_WINDOW (API 34+)
            "SECURE_WINDOW" to "Current window is protected (FLAG_SECURE) and cannot be captured"
        else ->
            "EXECUTION_FAILED" to "Android takeScreenshot failed (error_code=$code)"
    }

    private fun recycleCompat(node: AccessibilityNodeInfo?) {
        if (node != null && Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
            @Suppress("DEPRECATION")
            runCatching { node.recycle() }
        }
    }

    companion object {
        private const val SYSTEM_UI_PACKAGE = "com.android.systemui"
        private const val MIN_SCREENSHOT_INTERVAL_MS = 1_050L

        private val instanceRef = AtomicReference<PulseAccessibilityService?>(null)

        fun isConnected(): Boolean = instanceRef.get() != null

        fun activeForegroundPackage(): String? = instanceRef.get()?.activeForegroundPackageInternal()

        fun isEnabledInSettings(context: Context): Boolean {
            if (isConnected()) return true
            val enabled = runCatching {
                Settings.Secure.getString(
                    context.contentResolver,
                    Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
                )
            }.getOrNull().orEmpty()
            if (enabled.isBlank()) return false
            val target = ComponentName(context, PulseAccessibilityService::class.java)
            return enabled.split(':').any { raw ->
                val parsed = ComponentName.unflattenFromString(raw.trim())
                parsed != null && parsed == target
            }
        }

        private fun computeScreenMetrics(context: Context): ScreenMetrics {
            val wm = context.getSystemService(Context.WINDOW_SERVICE) as? WindowManager
            val dm = context.getSystemService(Context.DISPLAY_SERVICE) as? DisplayManager
            val display = dm?.getDisplay(Display.DEFAULT_DISPLAY)
            val rotationDeg = when (display?.rotation) {
                Surface.ROTATION_90 -> 90
                Surface.ROTATION_180 -> 180
                Surface.ROTATION_270 -> 270
                else -> 0
            }
            val densityDpi = context.resources.displayMetrics.densityDpi
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R && wm != null) {
                val bounds = wm.currentWindowMetrics.bounds
                return ScreenMetrics(
                    width = bounds.width(),
                    height = bounds.height(),
                    densityDpi = densityDpi,
                    rotationDegrees = rotationDeg,
                )
            }
            val outMetrics = DisplayMetrics()
            @Suppress("DEPRECATION")
            display?.getRealMetrics(outMetrics)
            val w = if (outMetrics.widthPixels > 0) outMetrics.widthPixels else context.resources.displayMetrics.widthPixels
            val h = if (outMetrics.heightPixels > 0) outMetrics.heightPixels else context.resources.displayMetrics.heightPixels
            return ScreenMetrics(
                width = w,
                height = h,
                densityDpi = densityDpi,
                rotationDegrees = rotationDeg,
            )
        }

        fun createLiveController(appContext: Context): ScreenInteractionController =
            LiveScreenInteractionController(appContext.applicationContext)
    }

    private class LiveScreenInteractionController(
        private val appContext: Context,
    ) : ScreenInteractionController {

        override fun isAccessibilityConnected(): Boolean = isConnected()

        override fun activeForegroundPackage(): String? =
            instanceRef.get()?.activeForegroundPackageInternal()

        override fun visibleApplicationPackages(): List<String> =
            instanceRef.get()?.visibleApplicationPackagesInternal().orEmpty()

        override fun screenMetrics(): ScreenMetrics =
            instanceRef.get()?.screenMetricsInternal() ?: computeScreenMetrics(appContext)

        override suspend fun captureScreen(
            format: String,
            quality: Int,
            maxDimension: Int,
            displayId: Int,
        ): ActionResult {
            val svc = instanceRef.get()
                ?: return ActionResult.Failure(
                    "PERMISSION_DENIED",
                    "Accessibility service is not enabled or disconnected",
                )
            return svc.captureScreenInternal(format, quality, maxDimension, displayId)
        }

        override suspend fun dumpUiTree(
            interactiveOnly: Boolean,
            includeInvisible: Boolean,
            maxDepth: Int,
            maxNodes: Int,
            query: String?,
            allWindows: Boolean,
        ): ActionResult {
            val svc = instanceRef.get()
                ?: return ActionResult.Failure(
                    "PERMISSION_DENIED",
                    "Accessibility service is not enabled or disconnected",
                )
            return svc.dumpUiTreeInternal(interactiveOnly, includeInvisible, maxDepth, maxNodes, query, allWindows)
        }

        override suspend fun findNode(
            text: String?,
            contentDesc: String?,
            viewId: String?,
            occurrence: Int,
        ): MatchedUiNode? {
            return instanceRef.get()?.findNodeInternal(text, contentDesc, viewId, occurrence)
        }

        override suspend fun tap(x: Float, y: Float, durationMs: Long, count: Int): ActionResult {
            val svc = instanceRef.get()
                ?: return ActionResult.Failure(
                    "PERMISSION_DENIED",
                    "Accessibility service is not enabled or disconnected",
                )
            return svc.tapInternal(x, y, durationMs, count)
        }

        override suspend fun swipe(
            points: List<TouchPoint>,
            durationMs: Long,
            holdStartMs: Long,
        ): ActionResult {
            val svc = instanceRef.get()
                ?: return ActionResult.Failure(
                    "PERMISSION_DENIED",
                    "Accessibility service is not enabled or disconnected",
                )
            return svc.swipeInternal(points, durationMs, holdStartMs)
        }

        override suspend fun inputText(
            text: String,
            clear: Boolean,
            append: Boolean,
            submit: Boolean,
            viewId: String?,
            textMatch: String?,
            hint: String?,
            x: Float?,
            y: Float?,
        ): ActionResult {
            val svc = instanceRef.get()
                ?: return ActionResult.Failure(
                    "PERMISSION_DENIED",
                    "Accessibility service is not enabled or disconnected",
                )
            return svc.inputTextInternal(text, clear, append, submit, viewId, textMatch, hint, x, y)
        }

        override suspend fun performGlobalKey(key: String): ActionResult {
            val svc = instanceRef.get()
                ?: return ActionResult.Failure(
                    "PERMISSION_DENIED",
                    "Accessibility service is not enabled or disconnected",
                )
            return svc.performGlobalKeyInternal(key)
        }

        override fun resolveLaunchPackage(packageName: String?, appName: String?): String? {
            val pkg = packageName?.trim().orEmpty()
            if (pkg.isNotEmpty()) return pkg

            val query = appName?.trim()?.lowercase().orEmpty()
            if (query.isEmpty()) return null

            val pm = appContext.packageManager
            val launcherIntent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
            val resolved = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                pm.queryIntentActivities(launcherIntent, PackageManager.ResolveInfoFlags.of(0))
            } else {
                @Suppress("DEPRECATION")
                pm.queryIntentActivities(launcherIntent, 0)
            }
            val candidates = resolved.mapNotNull { info ->
                val pName = info.activityInfo?.packageName ?: return@mapNotNull null
                val label = runCatching { info.loadLabel(pm).toString().trim() }.getOrDefault("")
                pName to label
            }

            return candidates.firstOrNull { (_, lbl) -> lbl.equals(query, ignoreCase = true) }?.first
                ?: candidates.firstOrNull { (_, lbl) -> lbl.lowercase().startsWith(query) }?.first
                ?: candidates.firstOrNull { (_, lbl) -> lbl.lowercase().contains(query) }?.first
        }

        override suspend fun launchApp(packageName: String): ActionResult {
            val pm = appContext.packageManager
            val intent = pm.getLaunchIntentForPackage(packageName)
                ?: return ActionResult.Failure(
                    errorCode = "NOT_FOUND",
                    message = "No launchable activity found for package '$packageName'",
                )
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED)
            val launcherContext: Context = instanceRef.get() ?: appContext
            return try {
                withContext(Dispatchers.Main) {
                    launcherContext.startActivity(intent)
                }
                val label = runCatching {
                    val info = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                        pm.getApplicationInfo(packageName, PackageManager.ApplicationInfoFlags.of(0))
                    } else {
                        @Suppress("DEPRECATION")
                        pm.getApplicationInfo(packageName, 0)
                    }
                    pm.getApplicationLabel(info).toString()
                }.getOrDefault(packageName)

                ActionResult.Success(
                    buildJsonObject {
                        put("launched", true)
                        put("package_name", packageName)
                        put("app_name", label)
                    },
                )
            } catch (e: Exception) {
                ActionResult.Failure("EXECUTION_FAILED", e.message ?: "Failed to launch $packageName")
            }
        }
    }
}
