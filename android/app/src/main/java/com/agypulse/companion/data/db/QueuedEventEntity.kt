package com.agypulse.companion.data.db

import androidx.room.ColumnInfo
import androidx.room.Entity
import androidx.room.Index
import androidx.room.PrimaryKey

@Entity(
    tableName = "queued_events",
    indices = [
        Index(value = ["event_id"], unique = true),
        Index(value = ["dedupe_key"], unique = true),
    ],
)
data class QueuedEventEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0L,
    @ColumnInfo(name = "event_id") val eventId: String,
    @ColumnInfo(name = "kind") val kind: String,
    @ColumnInfo(name = "dedupe_key") val dedupeKey: String,
    @ColumnInfo(name = "priority") val priority: String,
    @ColumnInfo(name = "data_json") val dataJson: String,
    @ColumnInfo(name = "created_at_ms") val createdAtMs: Long,
    @ColumnInfo(name = "retry_count") val retryCount: Int = 0,
)
