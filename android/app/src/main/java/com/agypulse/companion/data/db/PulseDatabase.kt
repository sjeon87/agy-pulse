package com.agypulse.companion.data.db

import android.content.Context
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.room.migration.Migration
import androidx.sqlite.db.SupportSQLiteDatabase

@Database(
    entities = [
        QueuedEventEntity::class,
        ActivityLogEntity::class,
        ChatMessageEntity::class,
        ChatOutboxEntity::class,
    ],
    version = 4,
    exportSchema = false,
)
abstract class PulseDatabase : RoomDatabase() {
    abstract fun queuedEventDao(): QueuedEventDao
    abstract fun activityLogDao(): ActivityLogDao
    abstract fun chatMessageDao(): ChatMessageDao
    abstract fun chatOutboxDao(): ChatOutboxDao

    companion object {
        val MIGRATION_1_2: Migration = object : Migration(1, 2) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL(
                    """
                    CREATE TABLE IF NOT EXISTS `chat_messages` (
                        `id` INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
                        `local_key` TEXT NOT NULL,
                        `server_seq` INTEGER NOT NULL,
                        `role` TEXT NOT NULL,
                        `source` TEXT NOT NULL,
                        `title` TEXT NOT NULL,
                        `text` TEXT NOT NULL,
                        `attachment_summary` TEXT NOT NULL,
                        `status` TEXT NOT NULL,
                        `approval_id` TEXT NOT NULL,
                        `approval_tool` TEXT NOT NULL,
                        `approval_reason` TEXT NOT NULL,
                        `timestamp_ms` INTEGER NOT NULL
                    )
                    """.trimIndent(),
                )
                db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS `index_chat_messages_local_key` ON `chat_messages` (`local_key`)")
                db.execSQL("CREATE INDEX IF NOT EXISTS `index_chat_messages_approval_id` ON `chat_messages` (`approval_id`)")

                db.execSQL(
                    """
                    CREATE TABLE IF NOT EXISTS `chat_outbox` (
                        `id` INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
                        `client_msg_id` TEXT NOT NULL,
                        `text` TEXT NOT NULL,
                        `attachments_json` TEXT NOT NULL,
                        `created_at_ms` INTEGER NOT NULL
                    )
                    """.trimIndent(),
                )
                db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS `index_chat_outbox_client_msg_id` ON `chat_outbox` (`client_msg_id`)")
            }
        }

        val MIGRATION_2_3: Migration = object : Migration(2, 3) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("ALTER TABLE `chat_messages` ADD COLUMN `approval_rule_label` TEXT NOT NULL DEFAULT ''")
                db.execSQL("ALTER TABLE `chat_messages` ADD COLUMN `approval_rule_scope` TEXT NOT NULL DEFAULT ''")
            }
        }

        val MIGRATION_3_4: Migration = object : Migration(3, 4) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("ALTER TABLE `chat_messages` ADD COLUMN `approval_request_reason` TEXT NOT NULL DEFAULT ''")
            }
        }

        fun build(context: Context): PulseDatabase =
            Room.databaseBuilder(
                context.applicationContext,
                PulseDatabase::class.java,
                "agy_pulse_companion.db",
            )
                .addMigrations(MIGRATION_1_2, MIGRATION_2_3, MIGRATION_3_4)
                .fallbackToDestructiveMigration(dropAllTables = true)
                .build()
    }
}
