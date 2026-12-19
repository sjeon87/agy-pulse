package com.agypulse.companion.data.db

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.Query
import kotlinx.coroutines.flow.Flow

@Dao
interface ActivityLogDao {
    @Insert
    suspend fun insert(entry: ActivityLogEntity): Long

    @Query("SELECT * FROM activity_logs ORDER BY id DESC LIMIT :limit")
    fun recentFlow(limit: Int = 100): Flow<List<ActivityLogEntity>>

    @Query(
        """
        UPDATE activity_logs
        SET status = :status
        WHERE id = (
            SELECT id FROM activity_logs
            WHERE kind = :kind AND detail LIKE '%' || :eventId || '%'
            ORDER BY id DESC LIMIT 1
        )
        """,
    )
    suspend fun updateStatusByEventId(kind: String, eventId: String, status: String)

    @Query(
        """
        DELETE FROM activity_logs
        WHERE id NOT IN (SELECT id FROM activity_logs ORDER BY id DESC LIMIT :maxRows)
        """,
    )
    suspend fun trimToMax(maxRows: Int = 300)

    @Query("DELETE FROM activity_logs")
    suspend fun clearAll()
}
