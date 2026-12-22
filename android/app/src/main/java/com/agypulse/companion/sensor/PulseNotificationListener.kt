package com.agypulse.companion.sensor

import android.app.ActivityOptions
import android.app.PendingIntent
import android.app.RemoteInput
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import com.agypulse.companion.AgyPulseApp
import com.agypulse.companion.action.ActionResult
import com.agypulse.companion.action.NotificationController
import com.agypulse.companion.action.QuickActionCandidate
import com.agypulse.companion.action.QuickActionMatch
import com.agypulse.companion.action.QuickActionMatcher
import com.agypulse.companion.protocol.NotificationExtractor
import com.agypulse.companion.protocol.NotificationPayload
import com.agypulse.companion.protocol.PulseJson
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicReference

class PulseNotificationListener : NotificationListenerService() {

    private val appNameCache = ConcurrentHashMap<String, String>()

    override fun onListenerConnected() {
        super.onListenerConnected()
        instanceRef.set(this)
        (application as? AgyPulseApp)?.onNotificationListenerStateChanged(true)
    }

    override fun onListenerDisconnected() {
        instanceRef.compareAndSet(this, null)
        (application as? AgyPulseApp)?.onNotificationListenerStateChanged(false)
        super.onListenerDisconnected()
    }

    override fun onDestroy() {
        instanceRef.compareAndSet(this, null)
        super.onDestroy()
    }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        if (sbn == null) return
        val app = application as? AgyPulseApp ?: return
        val settings = app.settingsRepository.current

        if (!settings.shouldForwardPackage(sbn.packageName)) return
        val payload = NotificationExtractor.extract(sbn, resolveAppName(sbn.packageName))
        if (settings.ignoreOngoing && payload.isOngoing) return
        if (settings.ignoreGroupSummary && payload.isGroupSummary) return
        if (!NotificationExtractor.hasMeaningfulContent(payload)) return

        val dedupeKey = NotificationExtractor.buildDedupeKey(payload, "notification.posted")
        val dataObj = PulseJson.encodeToJsonElement(NotificationPayload.serializer(), payload).jsonObject
        val headline = payload.conversationTitle.ifBlank { payload.title.ifBlank { payload.text.take(60) } }

        app.bridgeCoordinator.enqueueEvent(
            kind = "notification.posted",
            dedupeKey = dedupeKey,
            priority = "normal",
            data = dataObj,
            logTitle = "[${payload.appName}] ${headline.ifBlank { "알림" }}",
            logDetail = payload.text.ifBlank { payload.bigText }.take(180),
        )
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification?) {
        if (sbn == null) return
        val app = application as? AgyPulseApp ?: return
        val settings = app.settingsRepository.current
        if (!settings.forwardNotificationRemoved) return
        if (!settings.shouldForwardPackage(sbn.packageName)) return

        val payload = NotificationExtractor.extract(sbn, resolveAppName(sbn.packageName))
        if (settings.ignoreOngoing && payload.isOngoing) return
        if (settings.ignoreGroupSummary && payload.isGroupSummary) return

        val dedupeKey = NotificationExtractor.buildDedupeKey(payload, "notification.removed")
        val dataObj = PulseJson.encodeToJsonElement(NotificationPayload.serializer(), payload).jsonObject
        app.bridgeCoordinator.enqueueEvent(
            kind = "notification.removed",
            dedupeKey = dedupeKey,
            priority = "low",
            data = dataObj,
            logTitle = "[${payload.appName}] 알림 제거",
            logDetail = payload.title.ifBlank { payload.text }.take(140),
        )
    }

    internal fun listActivePayloads(packageFilter: String?, includeOngoing: Boolean): List<NotificationPayload> {
        val current = runCatching { activeNotifications }.getOrNull() ?: return emptyList()
        return current
            .asSequence()
            .filter { it.packageName != packageName }
            .filter { packageFilter == null || it.packageName == packageFilter }
            .filter { includeOngoing || !it.isOngoing }
            .map { NotificationExtractor.extract(it, resolveAppName(it.packageName)) }
            .filter { !it.isGroupSummary && NotificationExtractor.hasMeaningfulContent(it) }
            .sortedByDescending { it.postTimeMs }
            .toList()
    }

    internal fun activeCount(): Int {
        return runCatching {
            activeNotifications?.count { it.packageName != packageName && !it.isOngoing } ?: 0
        }.getOrDefault(0)
    }

    internal fun replyInternal(key: String, text: String): ActionResult {
        val sbn = findActiveByKey(key)
            ?: return ActionResult.Failure("NOT_FOUND", "Active notification not found for key: $key")

        val replyAction = sbn.notification.actions
            ?.firstOrNull { !it.remoteInputs.isNullOrEmpty() && it.actionIntent != null }
            ?: return ActionResult.Failure("NOT_FOUND", "Notification has no inline RemoteInput reply action")

        val remoteInputs = replyAction.remoteInputs
        val fillInIntent = Intent()
        val resultsBundle = Bundle()
        for (ri in remoteInputs) {
            resultsBundle.putCharSequence(ri.resultKey, text)
        }
        RemoteInput.addResultsToIntent(remoteInputs, fillInIntent, resultsBundle)

        return try {
            replyAction.actionIntent.send(this, 0, fillInIntent)
            ActionResult.Success(
                buildJsonObject {
                    put("key", key)
                    put("package_name", sbn.packageName)
                    put("replied", true)
                    put("action_title", replyAction.title?.toString().orEmpty())
                },
            )
        } catch (e: PendingIntent.CanceledException) {
            ActionResult.Failure("EXECUTION_FAILED", "Reply PendingIntent was canceled: ${e.message}")
        } catch (e: Exception) {
            ActionResult.Failure("EXECUTION_FAILED", e.message ?: "Failed to send reply")
        }
    }

    internal fun invokeActionInternal(
        key: String,
        actionTitle: String?,
        actionIndex: Int?,
        text: String?,
    ): ActionResult {
        val sbn = findActiveByKey(key)
            ?: return ActionResult.Failure("NOT_FOUND", "Active notification not found for key: $key")

        val rawActions = sbn.notification.actions
        if (rawActions.isNullOrEmpty()) {
            return ActionResult.Failure("NOT_FOUND", "Notification has no quick actions")
        }

        val candidates = rawActions.mapIndexed { idx, act ->
            QuickActionCandidate(
                index = idx,
                title = act.title?.toString()?.trim().orEmpty(),
                hasIntent = act.actionIntent != null,
            )
        }
        val matched = when (val res = QuickActionMatcher.resolve(candidates, actionTitle, actionIndex)) {
            is QuickActionMatch.Error -> return ActionResult.Failure(res.errorCode, res.message)
            is QuickActionMatch.Matched -> res.candidate
        }

        val target = rawActions[matched.index]
        val actionIntent = target.actionIntent
            ?: return ActionResult.Failure("NOT_FOUND", "Quick action has no executable actionIntent")

        val remoteInputs = target.remoteInputs
        val needsRemoteInput = !remoteInputs.isNullOrEmpty()
        val fillInIntent = if (needsRemoteInput) {
            val inputText = text?.takeIf { it.isNotBlank() }
                ?: return ActionResult.Failure(
                    "INVALID_PARAMS",
                    "Quick action '${matched.title}' requires non-blank 'text' for RemoteInput",
                )
            val intent = Intent()
            val resultsBundle = Bundle()
            for (ri in remoteInputs) {
                resultsBundle.putCharSequence(ri.resultKey, inputText)
            }
            RemoteInput.addResultsToIntent(remoteInputs, intent, resultsBundle)
            intent
        } else {
            null
        }

        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                val opts = ActivityOptions.makeBasic()
                opts.setPendingIntentBackgroundActivityStartMode(
                    ActivityOptions.MODE_BACKGROUND_ACTIVITY_START_ALLOWED,
                )
                actionIntent.send(this, 0, fillInIntent, null, null, null, opts.toBundle())
            } else if (fillInIntent != null) {
                actionIntent.send(this, 0, fillInIntent)
            } else {
                actionIntent.send()
            }
            ActionResult.Success(
                buildJsonObject {
                    put("key", key)
                    put("package_name", sbn.packageName)
                    put("action_index", matched.index)
                    put("action_title", matched.title)
                    put("executed", true)
                    put("used_remote_input", needsRemoteInput)
                },
            )
        } catch (e: PendingIntent.CanceledException) {
            ActionResult.Failure("EXECUTION_FAILED", "Quick action PendingIntent was canceled: ${e.message}")
        } catch (e: Exception) {
            ActionResult.Failure("EXECUTION_FAILED", e.message ?: "Failed to invoke quick action")
        }
    }

    internal fun dismissInternal(key: String): ActionResult {
        val sbn = findActiveByKey(key)
            ?: return ActionResult.Failure("NOT_FOUND", "Active notification not found for key: $key")
        if (!sbn.isClearable) {
            return ActionResult.Failure("EXECUTION_FAILED", "Notification is ongoing / not clearable")
        }
        cancelNotification(key)
        return ActionResult.Success(
            buildJsonObject {
                put("key", key)
                put("package_name", sbn.packageName)
                put("dismissed", true)
            },
        )
    }

    internal fun openInternal(key: String): ActionResult {
        val sbn = findActiveByKey(key)
            ?: return ActionResult.Failure("NOT_FOUND", "Active notification not found for key: $key")
        val contentIntent = sbn.notification.contentIntent
            ?: return ActionResult.Failure("NOT_FOUND", "Notification has no contentIntent")

        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                val opts = ActivityOptions.makeBasic()
                opts.setPendingIntentBackgroundActivityStartMode(
                    ActivityOptions.MODE_BACKGROUND_ACTIVITY_START_ALLOWED,
                )
                contentIntent.send(this, 0, null, null, null, null, opts.toBundle())
            } else {
                contentIntent.send()
            }
            ActionResult.Success(
                buildJsonObject {
                    put("key", key)
                    put("package_name", sbn.packageName)
                    put("opened", true)
                },
            )
        } catch (e: Exception) {
            ActionResult.Failure("EXECUTION_FAILED", e.message ?: "Failed to open notification")
        }
    }

    internal fun resolvePackageInternal(key: String): String? = findActiveByKey(key)?.packageName

    private fun findActiveByKey(key: String): StatusBarNotification? {
        return runCatching { activeNotifications?.firstOrNull { it.key == key } }.getOrNull()
    }

    private fun resolveAppName(pkg: String): String {
        return appNameCache.computeIfAbsent(pkg) {
            runCatching {
                val pm = packageManager
                val appInfo = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    pm.getApplicationInfo(pkg, PackageManager.ApplicationInfoFlags.of(0))
                } else {
                    @Suppress("DEPRECATION")
                    pm.getApplicationInfo(pkg, 0)
                }
                pm.getApplicationLabel(appInfo).toString()
            }.getOrDefault(pkg)
        }
    }

    companion object {
        private val instanceRef = AtomicReference<PulseNotificationListener?>(null)

        fun isConnected(): Boolean = instanceRef.get() != null

        fun activeNotificationCount(): Int = instanceRef.get()?.activeCount() ?: 0

        val liveController: NotificationController = object : NotificationController {
            override fun isListenerConnected(): Boolean = isConnected()

            override fun listActiveNotifications(
                packageFilter: String?,
                includeOngoing: Boolean,
            ): List<NotificationPayload> {
                return instanceRef.get()?.listActivePayloads(packageFilter, includeOngoing).orEmpty()
            }

            override fun resolvePackageForKey(key: String): String? {
                return instanceRef.get()?.resolvePackageInternal(key)
            }

            override fun replyToNotification(key: String, text: String): ActionResult {
                val svc = instanceRef.get()
                    ?: return ActionResult.Failure("PERMISSION_DENIED", "Notification listener is not connected")
                return svc.replyInternal(key, text)
            }

            override fun invokeNotificationAction(
                key: String,
                actionTitle: String?,
                actionIndex: Int?,
                text: String?,
            ): ActionResult {
                val svc = instanceRef.get()
                    ?: return ActionResult.Failure("PERMISSION_DENIED", "Notification listener is not connected")
                return svc.invokeActionInternal(key, actionTitle, actionIndex, text)
            }

            override fun dismissNotification(key: String): ActionResult {
                val svc = instanceRef.get()
                    ?: return ActionResult.Failure("PERMISSION_DENIED", "Notification listener is not connected")
                return svc.dismissInternal(key)
            }

            override fun openNotification(key: String): ActionResult {
                val svc = instanceRef.get()
                    ?: return ActionResult.Failure("PERMISSION_DENIED", "Notification listener is not connected")
                return svc.openInternal(key)
            }
        }
    }
}
