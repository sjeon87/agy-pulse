package com.agypulse.companion.data.db

import androidx.room.ColumnInfo
import androidx.room.Entity
import androidx.room.Index
import androidx.room.PrimaryKey

@Entity(
    tableName = "chat_messages",
    indices = [
        Index(value = ["local_key"], unique = true),
        Index(value = ["approval_id"]),
    ],
)
data class ChatMessageEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0L,
    @ColumnInfo(name = "local_key") val localKey: String,
    @ColumnInfo(name = "server_seq") val serverSeq: Long = 0L,
    @ColumnInfo(name = "role") val role: String, // user | assistant | proactive | system | approval
    @ColumnInfo(name = "source") val source: String = "android_chat",
    @ColumnInfo(name = "title") val title: String = "",
    @ColumnInfo(name = "text") val text: String = "",
    @ColumnInfo(name = "attachment_summary") val attachmentSummary: String = "",
    @ColumnInfo(name = "status") val status: String = "delivered", // pending | sent | delivered | failed | approval_pending | approved | rejected
    @ColumnInfo(name = "approval_id") val approvalId: String = "",
    @ColumnInfo(name = "approval_tool") val approvalTool: String = "",
    @ColumnInfo(name = "approval_reason") val approvalReason: String = "",
    @ColumnInfo(name = "approval_request_reason") val approvalRequestReason: String = "",
    @ColumnInfo(name = "approval_rule_label") val approvalRuleLabel: String = "",
    @ColumnInfo(name = "approval_rule_scope") val approvalRuleScope: String = "",
    @ColumnInfo(name = "timestamp_ms") val timestampMs: Long = System.currentTimeMillis(),
)
