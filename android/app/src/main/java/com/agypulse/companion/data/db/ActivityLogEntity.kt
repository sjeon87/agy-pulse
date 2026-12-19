package com.agypulse.companion.data.db

import androidx.room.ColumnInfo
import androidx.room.Entity
import androidx.room.PrimaryKey

@Entity(tableName = "activity_logs")
data class ActivityLogEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0L,
    @ColumnInfo(name = "timestamp_ms") val timestampMs: Long,
    @ColumnInfo(name = "direction") val direction: String, // "outbound" | "inbound" | "system"
    @ColumnInfo(name = "kind") val kind: String,
    @ColumnInfo(name = "title") val title: String,
    @ColumnInfo(name = "detail") val detail: String,
    @ColumnInfo(name = "status") val status: String, // "queued" | "accepted" | "filtered" | "duplicate" | "ok" | "error"
)
