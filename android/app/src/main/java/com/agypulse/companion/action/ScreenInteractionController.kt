package com.agypulse.companion.action

data class ScreenMetrics(
    val width: Int,
    val height: Int,
    val densityDpi: Int = 0,
    val rotationDegrees: Int = 0,
)

data class TouchPoint(
    val x: Float,
    val y: Float,
)

data class MatchedUiNode(
    val className: String,
    val viewId: String,
    val text: String,
    val contentDesc: String,
    val left: Int,
    val top: Int,
    val right: Int,
    val bottom: Int,
) {
    val centerX: Float
        get() = (left + right) / 2f

    val centerY: Float
        get() = (top + bottom) / 2f
}

/**
 * Pure Kotlin abstraction over Android's AccessibilityService + PackageManager so
 * screen capture and UI interaction actions remain fully JVM unit-testable.
 */
interface ScreenInteractionController {
    fun isAccessibilityConnected(): Boolean
    fun activeForegroundPackage(): String?
    fun visibleApplicationPackages(): List<String>
    fun screenMetrics(): ScreenMetrics

    suspend fun captureScreen(
        format: String,
        quality: Int,
        maxDimension: Int,
        displayId: Int,
    ): ActionResult

    suspend fun dumpUiTree(
        interactiveOnly: Boolean,
        includeInvisible: Boolean,
        maxDepth: Int,
        maxNodes: Int,
        query: String?,
        allWindows: Boolean,
    ): ActionResult

    suspend fun findNode(
        text: String?,
        contentDesc: String?,
        viewId: String?,
        occurrence: Int,
    ): MatchedUiNode?

    suspend fun tap(
        x: Float,
        y: Float,
        durationMs: Long,
        count: Int,
    ): ActionResult

    suspend fun swipe(
        points: List<TouchPoint>,
        durationMs: Long,
        holdStartMs: Long,
    ): ActionResult

    suspend fun inputText(
        text: String,
        clear: Boolean,
        append: Boolean,
        submit: Boolean,
        viewId: String?,
        textMatch: String?,
        hint: String?,
        x: Float?,
        y: Float?,
    ): ActionResult

    suspend fun performGlobalKey(key: String): ActionResult

    fun resolveLaunchPackage(packageName: String?, appName: String?): String?

    suspend fun launchApp(packageName: String): ActionResult
}

object NoOpScreenInteractionController : ScreenInteractionController {
    override fun isAccessibilityConnected(): Boolean = false
    override fun activeForegroundPackage(): String? = null
    override fun visibleApplicationPackages(): List<String> = emptyList()
    override fun screenMetrics(): ScreenMetrics = ScreenMetrics(1080, 2400, 420, 0)

    private fun disconnected(): ActionResult = ActionResult.Failure(
        errorCode = "PERMISSION_DENIED",
        message = "Accessibility service is not connected",
    )

    override suspend fun captureScreen(format: String, quality: Int, maxDimension: Int, displayId: Int): ActionResult =
        disconnected()

    override suspend fun dumpUiTree(
        interactiveOnly: Boolean,
        includeInvisible: Boolean,
        maxDepth: Int,
        maxNodes: Int,
        query: String?,
        allWindows: Boolean,
    ): ActionResult = disconnected()

    override suspend fun findNode(text: String?, contentDesc: String?, viewId: String?, occurrence: Int): MatchedUiNode? =
        null

    override suspend fun tap(x: Float, y: Float, durationMs: Long, count: Int): ActionResult = disconnected()
    override suspend fun swipe(points: List<TouchPoint>, durationMs: Long, holdStartMs: Long): ActionResult = disconnected()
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
    ): ActionResult = disconnected()

    override suspend fun performGlobalKey(key: String): ActionResult = disconnected()
    override fun resolveLaunchPackage(packageName: String?, appName: String?): String? = packageName?.trim()?.ifEmpty { null }
    override suspend fun launchApp(packageName: String): ActionResult = disconnected()
}
