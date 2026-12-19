package com.agypulse.companion.data.db

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import kotlinx.coroutines.flow.Flow

@Dao
interface ChatOutboxDao {
    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun enqueue(entity: ChatOutboxEntity): Long

    @Query("SELECT * FROM chat_outbox ORDER BY id ASC LIMIT :limit")
    suspend fun peekBatch(limit: Int = 20): List<ChatOutboxEntity>

    @Query("DELETE FROM chat_outbox WHERE client_msg_id = :clientMsgId")
    suspend fun deleteByClientMsgId(clientMsgId: String): Int

    @Query("SELECT COUNT(*) FROM chat_outbox")
    fun countFlow(): Flow<Int>

    @Query("DELETE FROM chat_outbox")
    suspend fun clearAll()
}
