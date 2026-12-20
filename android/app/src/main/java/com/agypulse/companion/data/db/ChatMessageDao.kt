package com.agypulse.companion.data.db

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import kotlinx.coroutines.flow.Flow

@Dao
interface ChatMessageDao {
    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun insertIgnore(entity: ChatMessageEntity): Long

    @Query("SELECT * FROM chat_messages ORDER BY id ASC")
    fun allFlow(): Flow<List<ChatMessageEntity>>

    @Query("UPDATE chat_messages SET status = :status, server_seq = :seq WHERE local_key = :localKey")
    suspend fun markAcked(localKey: String, status: String, seq: Long)

    @Query("SELECT * FROM chat_messages WHERE approval_id = :approvalId LIMIT 1")
    suspend fun findByApprovalId(approvalId: String): ChatMessageEntity?

    @Query("UPDATE chat_messages SET status = :status, approval_reason = :reason WHERE approval_id = :approvalId")
    suspend fun resolveApproval(approvalId: String, status: String, reason: String)

    @Query(
        "UPDATE chat_messages SET status = :status, approval_reason = :reason " +
            "WHERE approval_id = :approvalId AND status = 'approval_pending'",
    )
    suspend fun resolveApprovalIfPending(approvalId: String, status: String, reason: String): Int

    @Query("SELECT COUNT(*) FROM chat_messages WHERE role = 'approval' AND status = 'approval_pending'")
    fun pendingApprovalCountFlow(): Flow<Int>

    @Query("SELECT COUNT(*) FROM chat_messages WHERE role = 'approval' AND status = 'approval_pending'")
    suspend fun pendingApprovalCount(): Int

    @Query(
        """
        DELETE FROM chat_messages
        WHERE id NOT IN (SELECT id FROM chat_messages ORDER BY id DESC LIMIT :maxRows)
        """,
    )
    suspend fun trimToMax(maxRows: Int = 500)

    @Query("DELETE FROM chat_messages")
    suspend fun clearAll()
}
