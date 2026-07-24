import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:cryptography/cryptography.dart';
import 'package:im_core/core.dart';
import 'package:im_shared_features/chat.dart';
import 'package:path_provider/path_provider.dart';
import 'package:sqlite3/sqlite3.dart';

/// Account-isolated encrypted cache for plaintext of self-sent E2EE messages.
///
/// The cache is a history-recovery fallback. Payloads are AES-GCM encrypted,
/// account/session identifiers are hashed, and logout does not erase another
/// account's recovery material.
class DesktopSentMessageCache implements SentMessageCachePort {
  DesktopSentMessageCache({
    required String accountId,
    required SecureStoragePort secureStorage,
    String? databasePath,
    int maxEntries = 5000,
  })  : _accountHash = sha256.convert(utf8.encode(accountId)).toString(),
        _secureStorage = secureStorage,
        _databasePath = databasePath,
        _maxEntries = maxEntries {
    if (accountId.trim().isEmpty) {
      throw ArgumentError.value(accountId, 'accountId', 'must not be empty');
    }
    _ready = _initialize();
    _operationTail = _ready;
  }

  static const _table = 'sent_message_cache';
  static const _keyPrefix = 'im.desktop.sent-cache.key.v1';
  static final AesGcm _cipher = AesGcm.with256bits();

  final String _accountHash;
  final SecureStoragePort _secureStorage;
  final String? _databasePath;
  final int _maxEntries;
  late final Future<void> _ready;
  late Future<void> _operationTail;
  Database? _database;
  SecretKey? _secretKey;
  bool _disposed = false;

  @override
  Future<void> put({
    required String clientMessageId,
    required String plaintext,
    required String e2eeSessionId,
    String? serverMessageId,
  }) async {
    if (clientMessageId.isEmpty || plaintext.isEmpty) return;
    _ensureActive();
    await _serialized(() async {
      final createdAt = DateTime.now().toUtc().toIso8601String();
      final payload = await _encrypt({
        'clientMessageId': clientMessageId,
        'plaintext': plaintext,
        'e2eeSessionId': e2eeSessionId,
        'serverMessageId': serverMessageId,
        'createdAt': createdAt,
      });
      _requireDatabase().execute(
        'INSERT INTO $_table '
        '(account_hash, client_message_id, server_message_id, session_hash, '
        'payload, created_at) VALUES (?, ?, ?, ?, ?, ?) '
        'ON CONFLICT(account_hash, client_message_id) DO UPDATE SET '
        'server_message_id = excluded.server_message_id, '
        'session_hash = excluded.session_hash, payload = excluded.payload',
        [
          _accountHash,
          clientMessageId,
          serverMessageId,
          _hash(e2eeSessionId),
          payload,
          createdAt,
        ],
      );
      _trimToCapacity();
    });
  }

  @override
  Future<String?> getPlaintextByClientId(String clientMessageId) {
    if (clientMessageId.isEmpty) return Future<String?>.value();
    _ensureActive();
    return _serialized(() async {
      final rows = _requireDatabase().select(
        'SELECT payload FROM $_table '
        'WHERE account_hash = ? AND client_message_id = ? LIMIT 1',
        [_accountHash, clientMessageId],
      );
      return rows.isEmpty ? null : _plaintext(rows.first['payload'] as String);
    });
  }

  @override
  Future<String?> getPlaintextByServerId(String serverMessageId) {
    if (serverMessageId.isEmpty) return Future<String?>.value();
    _ensureActive();
    return _serialized(() async {
      final rows = _requireDatabase().select(
        'SELECT payload FROM $_table '
        'WHERE account_hash = ? AND server_message_id = ? LIMIT 1',
        [_accountHash, serverMessageId],
      );
      return rows.isEmpty ? null : _plaintext(rows.first['payload'] as String);
    });
  }

  @override
  Future<void> updateServerId(
    String clientMessageId,
    String serverMessageId,
  ) async {
    if (clientMessageId.isEmpty || serverMessageId.isEmpty) return;
    _ensureActive();
    await _serialized(() async {
      final rows = _requireDatabase().select(
        'SELECT payload FROM $_table '
        'WHERE account_hash = ? AND client_message_id = ? LIMIT 1',
        [_accountHash, clientMessageId],
      );
      if (rows.isEmpty) return;
      final data = await _decrypt(rows.first['payload'] as String);
      data['serverMessageId'] = serverMessageId;
      final payload = await _encrypt(data);
      _requireDatabase().execute(
        'UPDATE $_table SET server_message_id = ?, payload = ? '
        'WHERE account_hash = ? AND client_message_id = ?',
        [serverMessageId, payload, _accountHash, clientMessageId],
      );
    });
  }

  @override
  Future<void> clearAll() async {
    _ensureActive();
    await _serialized(() async {
      _requireDatabase().execute(
        'DELETE FROM $_table WHERE account_hash = ?',
        [_accountHash],
      );
    });
  }

  @override
  Future<void> clearSession(String e2eeSessionId) async {
    if (e2eeSessionId.isEmpty) return;
    _ensureActive();
    await _serialized(() async {
      _requireDatabase().execute(
        'DELETE FROM $_table WHERE account_hash = ? AND session_hash = ?',
        [_accountHash, _hash(e2eeSessionId)],
      );
    });
  }

  Future<void> dispose() async {
    if (_disposed) return;
    _disposed = true;
    await _operationTail.catchError((Object _) {});
    _database?.dispose();
    _database = null;
  }

  Future<void> _initialize() async {
    final keyName = '$_keyPrefix.$_accountHash';
    var encodedKey = await _secureStorage.read(keyName);
    if (encodedKey == null || encodedKey.isEmpty) {
      final generated = await _cipher.newSecretKey();
      encodedKey = base64Encode(await generated.extractBytes());
      await _secureStorage.write(keyName, encodedKey);
    }
    final bytes = base64Decode(encodedKey);
    if (bytes.length != 32) throw StateError('desktop_sent_cache_key_invalid');
    _secretKey = SecretKey(bytes);

    final path = await _resolveDatabasePath();
    final database = sqlite3.open(path);
    _database = database;
    database.execute('PRAGMA journal_mode = WAL');
    database.execute('PRAGMA synchronous = FULL');
    database.execute('PRAGMA busy_timeout = 5000');
    database.execute('''
      CREATE TABLE IF NOT EXISTS $_table (
        account_hash TEXT NOT NULL,
        client_message_id TEXT NOT NULL,
        server_message_id TEXT,
        session_hash TEXT NOT NULL,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (account_hash, client_message_id)
      )
    ''');
    database.execute('''
      CREATE UNIQUE INDEX IF NOT EXISTS idx_sent_cache_account_server
      ON $_table(account_hash, server_message_id)
      WHERE server_message_id IS NOT NULL
    ''');
    database.execute('''
      CREATE INDEX IF NOT EXISTS idx_sent_cache_account_session
      ON $_table(account_hash, session_hash)
    ''');
  }

  Future<String> _resolveDatabasePath() async {
    final explicitPath = _databasePath;
    if (explicitPath != null) {
      await File(explicitPath).parent.create(recursive: true);
      return explicitPath;
    }
    final supportDirectory = await getApplicationSupportDirectory();
    final cacheDirectory = Directory(
      '${supportDirectory.path}${Platform.pathSeparator}e2ee-cache',
    );
    await cacheDirectory.create(recursive: true);
    return '${cacheDirectory.path}${Platform.pathSeparator}sent.db';
  }

  void _trimToCapacity() {
    _requireDatabase().execute(
      'DELETE FROM $_table WHERE account_hash = ? AND client_message_id IN ( '
      'SELECT client_message_id FROM $_table WHERE account_hash = ? '
      'ORDER BY created_at DESC LIMIT -1 OFFSET ?)',
      [_accountHash, _accountHash, _maxEntries],
    );
  }

  Future<String?> _plaintext(String payload) async {
    final data = await _decrypt(payload);
    return data['plaintext'] as String?;
  }

  Future<String> _encrypt(Map<String, dynamic> data) async {
    final nonce = _cipher.newNonce();
    final box = await _cipher.encrypt(
      utf8.encode(jsonEncode(data)),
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

  Future<Map<String, dynamic>> _decrypt(String payload) async {
    final encoded = jsonDecode(payload) as Map<String, dynamic>;
    if (encoded['v'] != 1) throw StateError('desktop_sent_cache_payload');
    final cleartext = await _cipher.decrypt(
      SecretBox(
        base64Decode(encoded['c'] as String),
        nonce: base64Decode(encoded['n'] as String),
        mac: Mac(base64Decode(encoded['m'] as String)),
      ),
      secretKey: _requireSecretKey(),
      aad: utf8.encode(_accountHash),
    );
    return jsonDecode(utf8.decode(cleartext)) as Map<String, dynamic>;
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

  String _hash(String value) => sha256.convert(utf8.encode(value)).toString();

  Database _requireDatabase() =>
      _database ?? (throw StateError('desktop_sent_cache_not_initialized'));

  SecretKey _requireSecretKey() =>
      _secretKey ?? (throw StateError('desktop_sent_cache_key_unavailable'));

  void _ensureActive() {
    if (_disposed) throw StateError('desktop_sent_cache_disposed');
  }
}
