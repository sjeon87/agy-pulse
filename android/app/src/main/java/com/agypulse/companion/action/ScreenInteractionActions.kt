package com.agypulse.companion.action

import com.agypulse.companion.data.ActionPermissionKeys
import com.agypulse.companion.protocol.CapabilitySpec
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import kotlin.math.roundToInt

private fun resolveScreenPoint(
    rawX: Double,
    rawY: Double,
    normalized: Boolean,
    refWidth: Int?,
    refHeight: Int?,
    metrics: ScreenMetrics,
): TouchPoint? {
    if (!rawX.isFinite() || !rawY.isFinite()) return null
    val sw = metrics.width.coerceAtLeast(1).toDouble()
    val sh = metrics.height.coerceAtLeast(1).toDouble()
    return when {
        normalized -> {
            if (rawX < 0.0 || rawX > 1.0 || rawY < 0.0 || rawY > 1.0) return null
            TouchPoint((rawX * sw).toFloat(), (rawY * sh).toFloat())
        }
        refWidth != null && refHeight != null && refWidth > 0 && refHeight > 0 -> {
            if (rawX < 0.0 || rawY < 0.0) return null
            TouchPoint(
                (rawX * (sw / refWidth.toDouble())).toFloat(),
                (rawY * (sh / refHeight.toDouble())).toFloat(),
            )
        }
        else -> {
            if (rawX < 0.0 || rawY < 0.0) return null
            TouchPoint(rawX.toFloat(), rawY.toFloat())
        }
    }
}

private fun JsonObject.doubleParam(vararg keys: String): Double? {
    for (k in keys) {
        val v = this[k]?.jsonPrimitive?.doubleOrNull
        if (v != null) return v
    }
    return null
}

private fun JsonObject.intParam(vararg keys: String): Int? {
    for (k in keys) {
        val v = this[k]?.jsonPrimitive?.intOrNull
        if (v != null) return v
    }
    return null
}

class ScreenCaptureAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = "screen.capture",
        kind = "read",
        description = "Capture the current Android screen via AccessibilityService (Android 11+, returns base64 image + screen/image metrics)",
        paramsSchema = mapOf(
            "format" to "string? (jpeg|webp|png, default jpeg)",
            "quality" to "int? (10..100, default 80)",
            "max_dimension" to "int? (240..4096 or 0 for full res, default 1280)",
            "display_id" to "int? (default 0)",
        ),
    )

    override val policyKey: String = ActionPermissionKeys.SCREEN_READ
    override val supportsPerAppPolicy: Boolean = true

    override fun isServiceReady(ctx: ActionExecutionContext): Boolean = ctx.screen.isAccessibilityConnected()

    override fun resolveTargetPackages(params: JsonObject, ctx: ActionExecutionContext): List<String> {
        if (!ctx.screen.isAccessibilityConnected()) return emptyList()
        return ctx.screen.visibleApplicationPackages()
    }

    override suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult {
        if (!ctx.screen.isAccessibilityConnected()) {
            return ActionResult.Failure(
                errorCode = "PERMISSION_DENIED",
                message = "Accessibility service is not enabled or connected",
            )
        }
        val format = params["format"]?.jsonPrimitive?.contentOrNull?.trim()?.lowercase()?.ifEmpty { "jpeg" } ?: "jpeg"
        if (format !in setOf("jpeg", "jpg", "webp", "png")) {
            return ActionResult.Failure("INVALID_PARAMS", "Unsupported format '$format'; use jpeg, webp, or png")
        }
        val quality = (params["quality"]?.jsonPrimitive?.intOrNull ?: 80).coerceIn(10, 100)
        val rawMaxDim = params["max_dimension"]?.jsonPrimitive?.intOrNull ?: 1280
        val maxDimension = if (rawMaxDim == 0) 0 else rawMaxDim.coerceIn(240, 4096)
        val displayId = params["display_id"]?.jsonPrimitive?.intOrNull ?: 0
        if (displayId < 0) {
            return ActionResult.Failure("INVALID_PARAMS", "display_id must be >= 0")
        }
        val normFormat = if (format == "jpg") "jpeg" else format
        return ctx.screen.captureScreen(
            format = normFormat,
            quality = quality,
            maxDimension = maxDimension,
            displayId = displayId,
        )
    }
}

class UiTreeAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = "ui.tree",
        kind = "read",
        description = "Inspect the active window accessibility hierarchy (text, view_id, bounds, centers, clickable/editable flags; masks passwords)",
        paramsSchema = mapOf(
            "interactive_only" to "boolean? (default false)",
            "include_invisible" to "boolean? (default false)",
            "max_depth" to "int? (1..40, default 20)",
            "max_nodes" to "int? (1..500, default 150)",
            "query" to "string? (filter by text/content_desc/view_id/class)",
            "all_windows" to "boolean? (default false)",
        ),
    )

    override val policyKey: String = ActionPermissionKeys.SCREEN_READ
    override val supportsPerAppPolicy: Boolean = true

    override fun isServiceReady(ctx: ActionExecutionContext): Boolean = ctx.screen.isAccessibilityConnected()

    override fun resolveTargetPackages(params: JsonObject, ctx: ActionExecutionContext): List<String> {
        if (!ctx.screen.isAccessibilityConnected()) return emptyList()
        return ctx.screen.visibleApplicationPackages()
    }

    override suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult {
        if (!ctx.screen.isAccessibilityConnected()) {
            return ActionResult.Failure(
                errorCode = "PERMISSION_DENIED",
                message = "Accessibility service is not enabled or connected",
            )
        }
        val interactiveOnly = params["interactive_only"]?.jsonPrimitive?.booleanOrNull ?: false
        val includeInvisible = params["include_invisible"]?.jsonPrimitive?.booleanOrNull ?: false
        val maxDepth = (params["max_depth"]?.jsonPrimitive?.intOrNull ?: 20).coerceIn(1, 40)
        val maxNodes = (params["max_nodes"]?.jsonPrimitive?.intOrNull ?: 150).coerceIn(1, 500)
        val query = params["query"]?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null }
        val allWindows = params["all_windows"]?.jsonPrimitive?.booleanOrNull ?: false

        return ctx.screen.dumpUiTree(
            interactiveOnly = interactiveOnly,
            includeInvisible = includeInvisible,
            maxDepth = maxDepth,
            maxNodes = maxNodes,
            query = query,
            allWindows = allWindows,
        )
    }
}

class UiTapAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = "ui.tap",
        kind = "action",
        description = "Tap, double-tap, or long-press at screen coordinates (or matching text/content_desc/view_id element)",
        paramsSchema = mapOf(
            "x" to "number? (screen px, or 0..1 when normalized=true, or image px with ref_width/ref_height)",
            "y" to "number?",
            "normalized" to "boolean? (default false)",
            "ref_width" to "int? (optional reference image width for auto-scaling)",
            "ref_height" to "int? (optional reference image height for auto-scaling)",
            "text" to "string? (optional element text selector instead of x/y)",
            "content_desc" to "string? (optional element content_desc selector)",
            "view_id" to "string? (optional element view_id selector)",
            "occurrence" to "int? (0-based match index for element selector, default 0)",
            "long_press" to "boolean? (default false)",
            "duration_ms" to "int? (20..5000, default 80 or 650 for long_press)",
            "count" to "int? (1..3, default 1; 2 for double-tap)",
        ),
    )

    override val policyKey: String = ActionPermissionKeys.UI_CONTROL
    override val supportsPerAppPolicy: Boolean = true

    override fun isServiceReady(ctx: ActionExecutionContext): Boolean = ctx.screen.isAccessibilityConnected()

    override fun resolveTargetPackages(params: JsonObject, ctx: ActionExecutionContext): List<String> {
        if (!ctx.screen.isAccessibilityConnected()) return emptyList()
        return ctx.screen.visibleApplicationPackages()
    }

    override suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult {
        if (!ctx.screen.isAccessibilityConnected()) {
            return ActionResult.Failure(
                errorCode = "PERMISSION_DENIED",
                message = "Accessibility service is not enabled or connected",
            )
        }

        val longPress = params["long_press"]?.jsonPrimitive?.booleanOrNull ?: false
        val defaultDuration = if (longPress) 650L else 80L
        val durationMs = (params["duration_ms"]?.jsonPrimitive?.longOrNull ?: defaultDuration).coerceIn(20L, 5_000L)
        val count = (params["count"]?.jsonPrimitive?.intOrNull ?: 1).coerceIn(1, 3)

        val rawX = params.doubleParam("x")
        val rawY = params.doubleParam("y")
        val textSel = params["text"]?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null }
        val descSel = params["content_desc"]?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null }
        val idSel = params["view_id"]?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null }

        val targetPoint: TouchPoint
        var matchedNode: MatchedUiNode? = null

        if (rawX != null && rawY != null) {
            val normalized = params["normalized"]?.jsonPrimitive?.booleanOrNull ?: false
            val refW = params.intParam("ref_width", "image_width")
            val refH = params.intParam("ref_height", "image_height")
            targetPoint = resolveScreenPoint(rawX, rawY, normalized, refW, refH, ctx.screen.screenMetrics())
                ?: return ActionResult.Failure(
                    errorCode = "INVALID_PARAMS",
                    message = if (normalized) {
                        "Normalized coordinates must be within 0.0..1.0"
                    } else {
                        "Coordinates x and y must be finite non-negative numbers"
                    },
                )
        } else if (textSel != null || descSel != null || idSel != null) {
            val occurrence = (params["occurrence"]?.jsonPrimitive?.intOrNull ?: 0).coerceAtLeast(0)
            val node = ctx.screen.findNode(textSel, descSel, idSel, occurrence)
                ?: return ActionResult.Failure(
                    errorCode = "NOT_FOUND",
                    message = "No visible UI element matched selector (text=$textSel, content_desc=$descSel, view_id=$idSel)",
                )
            matchedNode = node
            targetPoint = TouchPoint(node.centerX, node.centerY)
        } else {
            return ActionResult.Failure(
                errorCode = "INVALID_PARAMS",
                message = "Provide either (x, y) coordinates or an element selector (text / content_desc / view_id)",
            )
        }

        val res = ctx.screen.tap(targetPoint.x, targetPoint.y, durationMs, count)
        if (res is ActionResult.Success && matchedNode != null) {
            val orig = res.data.jsonObject
            val enriched = buildJsonObject {
                orig.forEach { (k, v) -> put(k, v) }
                put(
                    "matched_node",
                    buildJsonObject {
                        put("class", matchedNode.className)
                        if (matchedNode.viewId.isNotEmpty()) put("view_id", matchedNode.viewId)
                        if (matchedNode.text.isNotEmpty()) put("text", matchedNode.text)
                        if (matchedNode.contentDesc.isNotEmpty()) put("content_desc", matchedNode.contentDesc)
                        put("center_x", matchedNode.centerX.roundToInt())
                        put("center_y", matchedNode.centerY.roundToInt())
                    },
                )
            }
            return ActionResult.Success(enriched)
        }
        return res
    }
}

class UiSwipeAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = "ui.swipe",
        kind = "action",
        description = "Swipe, scroll, drag-and-drop (with hold_start_ms), or trace a multi-point touch path",
        paramsSchema = mapOf(
            "start_x" to "number? (alias x1)",
            "start_y" to "number? (alias y1)",
            "end_x" to "number? (alias x2)",
            "end_y" to "number? (alias y2)",
            "points" to "array<{x,y}>? (2..20 waypoints for multi-point drag)",
            "direction" to "string? (up|down|left|right shorthand)",
            "distance" to "number? (0.1..0.9 fraction of screen for direction shorthand, default 0.55)",
            "normalized" to "boolean? (default false)",
            "ref_width" to "int? (optional reference image width)",
            "ref_height" to "int? (optional reference image height)",
            "duration_ms" to "int? (50..5000, default 320)",
            "hold_start_ms" to "int? (0..2500 long-press hold before dragging, default 0)",
        ),
    )

    override val policyKey: String = ActionPermissionKeys.UI_CONTROL
    override val supportsPerAppPolicy: Boolean = true

    override fun isServiceReady(ctx: ActionExecutionContext): Boolean = ctx.screen.isAccessibilityConnected()

    override fun resolveTargetPackages(params: JsonObject, ctx: ActionExecutionContext): List<String> {
        if (!ctx.screen.isAccessibilityConnected()) return emptyList()
        return ctx.screen.visibleApplicationPackages()
    }

    override suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult {
        if (!ctx.screen.isAccessibilityConnected()) {
            return ActionResult.Failure(
                errorCode = "PERMISSION_DENIED",
                message = "Accessibility service is not enabled or connected",
            )
        }

        val metrics = ctx.screen.screenMetrics()
        val normalized = params["normalized"]?.jsonPrimitive?.booleanOrNull ?: false
        val refW = params.intParam("ref_width", "image_width")
        val refH = params.intParam("ref_height", "image_height")
        val durationMs = (params["duration_ms"]?.jsonPrimitive?.longOrNull ?: 320L).coerceIn(50L, 5_000L)
        val holdStartMs = (params["hold_start_ms"]?.jsonPrimitive?.longOrNull ?: 0L).coerceIn(0L, 2_500L)

        val pointsArray = params["points"] as? JsonArray
        val direction = params["direction"]?.jsonPrimitive?.contentOrNull?.trim()?.lowercase()?.ifEmpty { null }
        val sx = params.doubleParam("start_x", "x1")
        val sy = params.doubleParam("start_y", "y1")
        val ex = params.doubleParam("end_x", "x2")
        val ey = params.doubleParam("end_y", "y2")

        val touchPoints: List<TouchPoint> = when {
            pointsArray != null -> {
                if (pointsArray.size < 2 || pointsArray.size > 20) {
                    return ActionResult.Failure("INVALID_PARAMS", "'points' must contain between 2 and 20 {x, y} objects")
                }
                val parsed = mutableListOf<TouchPoint>()
                for ((idx, el) in pointsArray.withIndex()) {
                    val obj = el as? JsonObject
                        ?: return ActionResult.Failure("INVALID_PARAMS", "points[$idx] must be a JSON object {x, y}")
                    val px = obj["x"]?.jsonPrimitive?.doubleOrNull
                    val py = obj["y"]?.jsonPrimitive?.doubleOrNull
                    if (px == null || py == null) {
                        return ActionResult.Failure("INVALID_PARAMS", "points[$idx] missing numeric x or y")
                    }
                    val pt = resolveScreenPoint(px, py, normalized, refW, refH, metrics)
                        ?: return ActionResult.Failure("INVALID_PARAMS", "points[$idx] has invalid coordinates")
                    parsed.add(pt)
                }
                parsed
            }

            sx != null && sy != null && ex != null && ey != null -> {
                val p1 = resolveScreenPoint(sx, sy, normalized, refW, refH, metrics)
                    ?: return ActionResult.Failure("INVALID_PARAMS", "Invalid start_x / start_y coordinates")
                val p2 = resolveScreenPoint(ex, ey, normalized, refW, refH, metrics)
                    ?: return ActionResult.Failure("INVALID_PARAMS", "Invalid end_x / end_y coordinates")
                listOf(p1, p2)
            }

            direction != null -> {
                val frac = (params["distance"]?.jsonPrimitive?.doubleOrNull ?: 0.55).coerceIn(0.1, 0.9)
                val sw = metrics.width.coerceAtLeast(1).toFloat()
                val sh = metrics.height.coerceAtLeast(1).toFloat()
                val half = (frac / 2.0).toFloat()
                when (direction) {
                    "up" -> listOf(
                        TouchPoint(sw * 0.5f, sh * (0.5f + half)),
                        TouchPoint(sw * 0.5f, sh * (0.5f - half)),
                    )
                    "down" -> listOf(
                        TouchPoint(sw * 0.5f, sh * (0.5f - half)),
                        TouchPoint(sw * 0.5f, sh * (0.5f + half)),
                    )
                    "left" -> listOf(
                        TouchPoint(sw * (0.5f + half), sh * 0.5f),
                        TouchPoint(sw * (0.5f - half), sh * 0.5f),
                    )
                    "right" -> listOf(
                        TouchPoint(sw * (0.5f - half), sh * 0.5f),
                        TouchPoint(sw * (0.5f + half), sh * 0.5f),
                    )
                    else -> return ActionResult.Failure(
                        "INVALID_PARAMS",
                        "Unsupported direction '$direction'; use up, down, left, or right",
                    )
                }
            }

            else -> return ActionResult.Failure(
                errorCode = "INVALID_PARAMS",
                message = "Provide (start_x, start_y, end_x, end_y), 'points', or 'direction'",
            )
        }

        return ctx.screen.swipe(
            points = touchPoints,
            durationMs = durationMs,
            holdStartMs = holdStartMs,
        )
    }
}

class UiInputTextAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = "ui.input_text",
        kind = "action",
        description = "Set or append text (supports Unicode/Korean) into the focused or matching editable input field",
        paramsSchema = mapOf(
            "text" to "string (required unless clear=true)",
            "clear" to "boolean? (default false)",
            "append" to "boolean? (default false)",
            "submit" to "boolean? (press IME enter after input, Android 11+, default false)",
            "view_id" to "string? (optional target field view_id)",
            "text_match" to "string? (optional target field text substring)",
            "hint" to "string? (optional target field hint substring)",
            "x" to "number? (optional tap coordinate to focus field before typing)",
            "y" to "number?",
            "normalized" to "boolean? (default false)",
            "ref_width" to "int?",
            "ref_height" to "int?",
        ),
    )

    override val policyKey: String = ActionPermissionKeys.UI_CONTROL
    override val supportsPerAppPolicy: Boolean = true

    override fun isServiceReady(ctx: ActionExecutionContext): Boolean = ctx.screen.isAccessibilityConnected()

    override fun resolveTargetPackages(params: JsonObject, ctx: ActionExecutionContext): List<String> {
        if (!ctx.screen.isAccessibilityConnected()) return emptyList()
        return ctx.screen.visibleApplicationPackages()
    }

    override suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult {
        if (!ctx.screen.isAccessibilityConnected()) {
            return ActionResult.Failure(
                errorCode = "PERMISSION_DENIED",
                message = "Accessibility service is not enabled or connected",
            )
        }
        val textPrimitive = params["text"] as? JsonPrimitive
        val text = textPrimitive?.contentOrNull
        val clear = params["clear"]?.jsonPrimitive?.booleanOrNull ?: false
        val append = params["append"]?.jsonPrimitive?.booleanOrNull ?: false
        val submit = params["submit"]?.jsonPrimitive?.booleanOrNull ?: false

        if (text == null && !clear) {
            return ActionResult.Failure("INVALID_PARAMS", "Parameter 'text' is required (unless clear=true)")
        }

        val rawX = params.doubleParam("x")
        val rawY = params.doubleParam("y")
        var tapX: Float? = null
        var tapY: Float? = null
        if (rawX != null || rawY != null) {
            if (rawX == null || rawY == null) {
                return ActionResult.Failure("INVALID_PARAMS", "Provide both 'x' and 'y' when tapping to focus")
            }
            val normalized = params["normalized"]?.jsonPrimitive?.booleanOrNull ?: false
            val refW = params.intParam("ref_width", "image_width")
            val refH = params.intParam("ref_height", "image_height")
            val pt = resolveScreenPoint(rawX, rawY, normalized, refW, refH, ctx.screen.screenMetrics())
                ?: return ActionResult.Failure("INVALID_PARAMS", "Invalid (x, y) focus coordinates")
            tapX = pt.x
            tapY = pt.y
        }

        return ctx.screen.inputText(
            text = text.orEmpty(),
            clear = clear,
            append = append,
            submit = submit,
            viewId = params["view_id"]?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null },
            textMatch = params["text_match"]?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null },
            hint = params["hint"]?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null },
            x = tapX,
            y = tapY,
        )
    }
}

class DeviceKeyAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = "device.key",
        kind = "action",
        description = "Perform a global Android navigation/system key action (back, home, recents, notifications, quick_settings, power_dialog, lock_screen, dismiss_notification_shade)",
        paramsSchema = mapOf(
            "key" to "string (back|home|recents|notifications|quick_settings|power_dialog|lock_screen|dismiss_notification_shade)",
        ),
    )

    override val policyKey: String = ActionPermissionKeys.UI_CONTROL
    override val supportsPerAppPolicy: Boolean = true

    override fun isServiceReady(ctx: ActionExecutionContext): Boolean = ctx.screen.isAccessibilityConnected()

    override fun resolveTargetPackages(params: JsonObject, ctx: ActionExecutionContext): List<String> {
        if (!ctx.screen.isAccessibilityConnected()) return emptyList()
        return ctx.screen.visibleApplicationPackages()
    }

    override suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult {
        if (!ctx.screen.isAccessibilityConnected()) {
            return ActionResult.Failure(
                errorCode = "PERMISSION_DENIED",
                message = "Accessibility service is not enabled or connected",
            )
        }
        val key = params["key"]?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
        if (key.isEmpty()) {
            return ActionResult.Failure("INVALID_PARAMS", "Missing required parameter 'key'")
        }
        return ctx.screen.performGlobalKey(key)
    }
}

class AppLaunchAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = "app.launch",
        kind = "action",
        description = "Launch an installed Android app by package_name or app_name",
        paramsSchema = mapOf(
            "package_name" to "string? (e.g. com.kakao.talk)",
            "app_name" to "string? (optional case-insensitive app label if package_name omitted)",
        ),
    )

    override val policyKey: String = ActionPermissionKeys.UI_CONTROL
    override val supportsPerAppPolicy: Boolean = true

    override fun resolveTargetPackage(params: JsonObject, ctx: ActionExecutionContext): String? {
        val pkg = params["package_name"]?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null }
        val appName = params["app_name"]?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null }
        return ctx.screen.resolveLaunchPackage(pkg, appName)
    }

    override suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult {
        val pkg = params["package_name"]?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null }
        val appName = params["app_name"]?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null }
        if (pkg == null && appName == null) {
            return ActionResult.Failure("INVALID_PARAMS", "Provide either 'package_name' or 'app_name'")
        }
        val resolvedPkg = ctx.screen.resolveLaunchPackage(pkg, appName)
            ?: return ActionResult.Failure("NOT_FOUND", "Could not find launchable app matching '${appName ?: pkg}'")
        return ctx.screen.launchApp(resolvedPkg)
    }
}
