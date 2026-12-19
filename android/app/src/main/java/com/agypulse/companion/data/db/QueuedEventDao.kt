package com.agypulse.companion.data.db

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import kotlinx.coroutines.flow.Flow

@Dao
interface QueuedEventDao {
    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun enqueue(entity: QueuedEventEntity): Long

    @Query("SELECT * FROM queued_events ORDER BY id ASC LIMIT :limit")
    suspend fun peekBatch(limit: Int = 25): List<QueuedEventEntity>

    @Query("DELETE FROM queued_events WHERE event_id = :eventId")
    suspend fun deleteByEventId(eventId: String): Int

    @Query("UPDATE queued_events SET retry_count = retry_count + 1 WHERE event_id = :eventId")
    suspend fun incrementRetry(eventId: String)

    @Query("DELETE FROM queued_events WHERE created_at_ms < :cutoffMs")
    suspend fun pruneOlderThan(cutoffMs: Long): Int

    @Query(
        """
        DELETE FROM queued_events
        WHERE id NOT IN (SELECT id FROM queued_events ORDER BY id DESC LIMIT :maxRows)
        """,
    )
    suspend fun trimToMax(maxRows: Int = 500): Int

    @Query("SELECT COUNT(*) FROM queued_events")
    fun countFlow(): Flow<Int>

    @Query("SELECT COUNT(*) FROM queued_events")
    suspend fun count(): Int

    @Query("DELETE FROM queued_events")
    suspend fun clearAll()
}
