import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'package:crypto/crypto.dart';
import 'package:cryptography/cryptography.dart';
import 'package:im_core/core.dart';
import 'package:im_shared_features/chat.dart';
import 'package:path_provider/path_provider.dart';
import 'package:sqlite3/sqlite3.dart';

/// Durable, account-scoped Desktop outbox.
///
/// SQLite stores only encrypted message payloads. The per-account AES-GCM key
/// is held by [SecureStoragePort] (Windows Credential Manager in production),
/// while the database key and rows use a one-way account hash. A unique SQL
/// constraint on `(account_hash, client_message_id)` provides crash-safe
/// client-message idempotency.
class DesktopPersistentOutbox implements OutboxPort {
  DesktopPersistentOutbox({
    required String accountId,
    required SecureStoragePort secureStorage,
    required bool Function() isOnline,
    String? databasePath,
    Duration Function(int retryCount)? retryDelay,
  })  : _accountHash = sha256.convert(utf8.encode(accountId)).toString(),
        _secureStorage = secureStorage,
        _isOnline = isOnline,
        _databasePath = databasePath,
        _retryDelay = retryDelay ?? _defaultRetryDelay {
    if (accountId.trim().isEmpty) {
      throw ArgumentError.value(accountId, 'accountId', 'must not be empty');
    }
    _ready = _initialize();
    _operationTail = _ready;
  }

  static const _schemaVersion = 1;
  static const _table = 'outbox_messages';
  static const _keyPrefix = 'im.desktop.outbox.key.v1';
  static final AesGcm _cipher = AesGcm.with256bits();
  static final Random _random = Random.secure();

  final String _accountHash;
  final SecureStoragePort _secureStorage;
  final bool Function() _isOnline;
  final String? _databasePath;
  final Duration Function(int retryCount) _retryDelay;
  final _eventsController = StreamController<OutboxEvent>.broadcast();

  late final Future<void> _ready;
  late Future<void> _operationTail;
  Database? _database;
  SecretKey? _secretKey;
  Timer? _retryTimer;
  bool _isRetrying = false;
  bool _disposed = false;
  Future<Message?> Function(OutboxMessage message)? _sender;

  @override
  Stream<OutboxEvent> get events => _eventsController.stream;

  @override
  Future<void> enqueue(OutboxMessage message) async {
    _ensureActive();
    await _serialized(() async {
      final database = _requireDatabase();
      final existing = database.select(
        'SELECT 1 FROM $_table '
        'WHERE account_hash = ? AND client_message_id = ? LIMIT 1',
        [_accountHash, message.clientMessageId],
      );
      if (existing.isNotEmpty) return;

      final normalized = message.copyWith(
        status: OutboxMessageStatus.pending,
        retryCount: 0,
      );
      await _insertOrReplace(normalized, nextRetryAt: null);
    });
    _eventsController.add(
      const OutboxEvent(type: OutboxEventType.messageAdded),
    );
  }

  @override
  Future<int> getPendingCount() {
    _ensureActive();
    return _serialized(() async {
      final rows = _requireDatabase().select(
        'SELECT COUNT(*) AS count FROM $_table '
        "WHERE account_hash = ? AND status IN ('pending', 'retrying')",
        [_accountHash],
      );
      return rows.first['count'] as int;
    });
  }

  @override
  Future<int> getFailedCount() {
    _ensureActive();
    return _serialized(() async {
      final rows = _requireDatabase().select(
        'SELECT COUNT(*) AS count FROM $_table '
        "WHERE account_hash = ? AND status = 'failed'",
        [_accountHash],
      );
      return rows.first['count'] as int;
    });
  }

  @override
  Future<void> retryAllFailed(
    Future<Message?> Function(OutboxMessage message) sender,
  ) async {
    _ensureActive();
    _sender = sender;
    _retryTimer?.cancel();
    await _serialized(() async {
      _requireDatabase().execute(
        'UPDATE $_table SET next_retry_at = NULL '
        'WHERE account_hash = ? '
        "AND status IN ('pending', 'failed')",
        [_accountHash],
      );
    });
    await _runRetryCycle();
  }

  @override
  Future<void> clearAll() async {
    _ensureActive();
    _retryTimer?.cancel();
    await _serialized(() async {
      _requireDatabase().execute(
        'DELETE FROM $_table WHERE account_hash = ?',
        [_accountHash],
      );
    });
  }

  Future<void> dispose() async {
    if (_disposed) return;
    _disposed = true;
    _retryTimer?.cancel();
    await _operationTail.catchError((Object _) {});
    _database?.dispose();
    _database = null;
    await _eventsController.close();
  }

  Future<void> _initialize() async {
    final keyName = '$_keyPrefix.$_accountHash';
    var encodedKey = await _secureStorage.read(keyName);
    if (encodedKey == null || encodedKey.isEmpty) {
      final generatedKey = await _cipher.newSecretKey();
      encodedKey = base64Encode(await generatedKey.extractBytes());
      await _secureStorage.write(keyName, encodedKey);
    }
    final keyBytes = base64Decode(encodedKey);
    if (keyBytes.length != 32) {
      throw StateError('desktop_outbox_key_invalid');
    }
    _secretKey = SecretKey(keyBytes);

    final path = await _resolveDatabasePath();
    final database = sqlite3.open(path);
    _database = database;
    database.execute('PRAGMA journal_mode = WAL');
    database.execute('PRAGMA synchronous = FULL');
    database.execute('PRAGMA busy_timeout = 5000');

    final currentVersion = database.userVersion;
    if (currentVersion > _schemaVersion) {
      throw StateError('desktop_outbox_schema_too_new');
    }
    if (currentVersion < 1) {
      database.execute('BEGIN IMMEDIATE');
      try {
        database.execute('''
          CREATE TABLE IF NOT EXISTS $_table (
            account_hash TEXT NOT NULL,
            client_message_id TEXT NOT NULL,
            payload TEXT NOT NULL,
            status TEXT NOT NULL,
            retry_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            next_retry_at TEXT,
            PRIMARY KEY (account_hash, client_message_id)
          )
        ''');
        database.execute('''
          CREATE INDEX IF NOT EXISTS idx_outbox_account_status_retry
          ON $_table(account_hash, status, next_retry_at)
        ''');
        database.userVersion = 1;
        database.execute('COMMIT');
      } catch (_) {
        database.execute('ROLLBACK');
        rethrow;
      }
    }

    // A process termination can leave a claimed row in `retrying`. Restore it
    // to a retryable state without deleting or duplicating the message.
    database.execute(
      "UPDATE $_table SET status = 'pending', next_retry_at = NULL "
      "WHERE account_hash = ? AND status = 'retrying'",
      [_accountHash],
    );
  }

  Future<String> _resolveDatabasePath() async {
    final explicitPath = _databasePath;
    if (explicitPath != null) {
      await File(explicitPath).parent.create(recursive: true);
      return explicitPath;
    }
    final supportDirectory = await getApplicationSupportDirectory();
    final outboxDirectory = Directory(
      '${supportDirectory.path}${Platform.pathSeparator}outbox',
    );
    await outboxDirectory.create(recursive: true);
    return '${outboxDirectory.path}${Platform.pathSeparator}messages.db';
  }

  Future<void> _runRetryCycle() async {
    if (_isRetrying || _disposed) return;
    _isRetrying = true;
    _eventsController.add(
      const OutboxEvent(type: OutboxEventType.retryAllStarted),
    );
    try {
      while (!_disposed && _isOnline()) {
        final message = await _claimNextEligible();
        if (message == null) break;

        _eventsController.add(
          const OutboxEvent(type: OutboxEventType.messageRetrying),
        );
        try {
          final sent = await _sender?.call(message);
          if (sent == null) throw StateError('outbox_sender_returned_null');
          await _delete(message.clientMessageId);
          _eventsController.add(
            OutboxEvent(type: OutboxEventType.messageSent, message: sent),
          );
        } catch (error) {
          await _markFailed(message, error);
          _eventsController.add(
            const OutboxEvent(type: OutboxEventType.messageFailed),
          );
        }
      }
    } finally {
      _isRetrying = false;
      _eventsController.add(
        const OutboxEvent(type: OutboxEventType.retryAllCompleted),
      );
      await _scheduleNextRetry();
    }
  }

  Future<OutboxMessage?> _claimNextEligible() {
    return _serialized(() async {
      final now = DateTime.now().toUtc().toIso8601String();
      final rows = _requireDatabase().select(
        'SELECT * FROM $_table '
        'WHERE account_hash = ? '
        "AND status IN ('pending', 'failed') "
        'AND (next_retry_at IS NULL OR next_retry_at <= ?) '
        'ORDER BY created_at ASC LIMIT 1',
        [_accountHash, now],
      );
      if (rows.isEmpty) return null;

      final message = await _decodeRow(rows.first);
      final claimed = message.copyWith(
        status: OutboxMessageStatus.retrying,
        retryCount: message.retryCount + 1,
        lastRetryAt: now,
      );
      await _insertOrReplace(claimed, nextRetryAt: null);
      return claimed;
    });
  }

  Future<void> _markFailed(OutboxMessage message, Object error) {
    return _serialized(() async {
      final delay = _retryDelay(message.retryCount);
      final nextRetry = DateTime.now().toUtc().add(delay).toIso8601String();
      final failed = message.copyWith(
        status: OutboxMessageStatus.failed,
        lastError: RetryableErrorClassifier.safeErrorCode(error),
        lastRetryAt: DateTime.now().toUtc().toIso8601String(),
      );
      await _insertOrReplace(failed, nextRetryAt: nextRetry);
    });
  }

  Future<void> _delete(String clientMessageId) {
    return _serialized(() async {
      _requireDatabase().execute(
        'DELETE FROM $_table '
        'WHERE account_hash = ? AND client_message_id = ?',
        [_accountHash, clientMessageId],
      );
    });
  }

  Future<void> _insertOrReplace(
    OutboxMessage message, {
    required String? nextRetryAt,
  }) async {
    final payload = await _encrypt(message.toMap());
    _requireDatabase().execute(
      'INSERT INTO $_table '
      '(account_hash, client_message_id, payload, status, retry_count, '
      'created_at, next_retry_at) VALUES (?, ?, ?, ?, ?, ?, ?) '
      'ON CONFLICT(account_hash, client_message_id) DO UPDATE SET '
      'payload = excluded.payload, status = excluded.status, '
      'retry_count = excluded.retry_count, '
      'next_retry_at = excluded.next_retry_at',
      [
        _accountHash,
        message.clientMessageId,
        payload,
        message.status.name,
        message.retryCount,
        message.createdAt ?? DateTime.now().toUtc().toIso8601String(),
        nextRetryAt,
      ],
    );
  }

  Future<OutboxMessage> _decodeRow(Row row) async {
    final raw = await _decrypt(row['payload'] as String);
    final decoded = OutboxMessage.fromMap(
      jsonDecode(raw) as Map<String, dynamic>,
    );
    return decoded.copyWith(
      status: OutboxMessageStatus.values.byName(row['status'] as String),
      retryCount: row['retry_count'] as int,
    );
  }

  Future<String> _encrypt(Map<String, dynamic> value) async {
    final nonce = _cipher.newNonce();
    final box = await _cipher.encrypt(
      utf8.encode(jsonEncode(value)),
      secretKey: _requireSecretKey(),
      nonce: nonce,
      aad: utf8.encode(_accountHash),
    );
    return jsonEncode({
      'v': 1,
      'n': base64Encode(box.nonce),
      'c': base64Encode(box.cipherText),
      'm': base64Encode(box.mac.bytes),
    });
  }

  Future<String> _decrypt(String payload) async {
    final encoded = jsonDecode(payload) as Map<String, dynamic>;
    if (encoded['v'] != 1) throw StateError('desktop_outbox_payload_version');
    final cleartext = await _cipher.decrypt(
      SecretBox(
        base64Decode(encoded['c'] as String),
        nonce: base64Decode(encoded['n'] as String),
        mac: Mac(base64Decode(encoded['m'] as String)),
      ),
      secretKey: _requireSecretKey(),
      aad: utf8.encode(_accountHash),
    );
    return utf8.decode(cleartext);
  }

  Future<void> _scheduleNextRetry() async {
    if (_disposed || _sender == null) return;
    final nextRetryAt = await _serialized(() async {
      final rows = _requireDatabase().select(
        'SELECT MIN(next_retry_at) AS next_retry_at FROM $_table '
        'WHERE account_hash = ? '
        "AND status IN ('pending', 'failed')",
        [_accountHash],
      );
      return rows.first['next_retry_at'] as String?;
    });
    if (nextRetryAt == null) return;

    final scheduled = DateTime.tryParse(nextRetryAt)?.toUtc();
    final delay = scheduled == null
        ? const Duration(seconds: 1)
        : scheduled.difference(DateTime.now().toUtc());
    _retryTimer?.cancel();
    _retryTimer = Timer(
      delay.isNegative ? Duration.zero : delay,
      () => unawaited(_runRetryCycle()),
    );
  }

  Future<T> _serialized<T>(Future<T> Function() action) {
    final previous = _operationTail;
    final release = Completer<void>();
    _operationTail = release.future;
    return (() async {
      try {
        await previous;
        return await action();
      } finally {
        release.complete();
      }
    })();
  }

  Database _requireDatabase() {
    return _database ?? (throw StateError('desktop_outbox_not_initialized'));
  }

  SecretKey _requireSecretKey() {
    return _secretKey ?? (throw StateError('desktop_outbox_key_unavailable'));
  }

  void _ensureActive() {
    if (_disposed) throw StateError('desktop_outbox_disposed');
  }

  static Duration _defaultRetryDelay(int retryCount) {
    final exponent = (retryCount - 1).clamp(0, 8);
    final baseSeconds = 1 << exponent;
    final cappedSeconds = min(baseSeconds, 300);
    final jitterMillis = _random.nextInt(cappedSeconds * 250 + 1);
    return Duration(seconds: cappedSeconds, milliseconds: jitterMillis);
  }
}
