USE service_user_service_db;

DROP PROCEDURE IF EXISTS add_e2ee_backup_column_if_missing;
DELIMITER //
CREATE PROCEDURE add_e2ee_backup_column_if_missing(
  IN p_column_name VARCHAR(64),
  IN p_definition TEXT
)
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'e2ee_key_backups'
      AND COLUMN_NAME = p_column_name
  ) THEN
    SET @ddl = CONCAT(
      'ALTER TABLE e2ee_key_backups ADD COLUMN ',
      p_column_name,
      ' ',
      p_definition
    );
    PREPARE stmt FROM @ddl;
    EXECUTE stmt;
    DEALLOCATE PREPARE stmt;
  END IF;
END //
DELIMITER ;

CALL add_e2ee_backup_column_if_missing(
  'source_device_id',
  'VARCHAR(64) NULL COMMENT ''E2EE device that created the backup'''
);
CALL add_e2ee_backup_column_if_missing(
  'backup_version',
  'INT NOT NULL DEFAULT 0 COMMENT ''Backup format version; 0 means no backup'''
);
CALL add_e2ee_backup_column_if_missing(
  'backup_format',
  'VARCHAR(32) NOT NULL DEFAULT ''none'' COMMENT ''Client-side encryption format'''
);
DROP PROCEDURE add_e2ee_backup_column_if_missing;

DROP PROCEDURE IF EXISTS add_e2ee_otk_unique_index;
DELIMITER //
CREATE PROCEDURE add_e2ee_otk_unique_index()
BEGIN
  DECLARE duplicate_groups BIGINT DEFAULT 0;

  SELECT COUNT(*) INTO duplicate_groups
  FROM (
    SELECT 1
    FROM e2ee_one_time_pre_keys
    WHERE pre_key_id IS NOT NULL
    GROUP BY user_id, device_id, pre_key_id
    HAVING COUNT(*) > 1
  ) AS duplicate_sets;

  IF duplicate_groups > 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'duplicate E2EE OTK IDs detected; revoke and re-register affected devices before migration';
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'e2ee_one_time_pre_keys'
      AND INDEX_NAME = 'uk_e2ee_otk_device_client_id'
  ) THEN
    ALTER TABLE e2ee_one_time_pre_keys
      ADD UNIQUE KEY uk_e2ee_otk_device_client_id (
        user_id,
        device_id,
        pre_key_id
      );
  END IF;
END //
DELIMITER ;

CALL add_e2ee_otk_unique_index();
DROP PROCEDURE add_e2ee_otk_unique_index;
