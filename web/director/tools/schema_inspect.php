<?php
declare(strict_types=1);
/*
 * Read-only schema inspection of a BOX2 booking-site database (Issue #11, ISSUE11_PHYSICAL_VALIDATION.md W1).
 *
 *   php schema_inspect.php /private/path/box2.sqlite > box2-schema.md
 *
 * Prints table, column and index names, the applied migration versions, and the PHP and SQLite versions, as
 * Markdown. Never a row: no names, emails, phone numbers, notes, tokens or counts. The database is opened
 * read-only (SQLite refuses every write through this connection), so it is safe while the site is live.
 * Compare the output with the expected list in docs/runbooks/ISSUE11_PHYSICAL_VALIDATION.md (appendix).
 */
if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit;
}
$path = $argv[1] ?? '';
if ($path === '' || !is_file($path) || !is_readable($path)) {
    fwrite(STDERR, "usage: php schema_inspect.php /private/path/box2.sqlite (a readable SQLite file)\n");
    exit(2);
}
try {
    $flags = defined('PDO::SQLITE_ATTR_OPEN_FLAGS') ? [PDO::SQLITE_ATTR_OPEN_FLAGS => PDO::SQLITE_OPEN_READONLY] : [];
    $db = new PDO('sqlite:' . $path, null, null, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION] + $flags);
    $db->exec('PRAGMA query_only = ON');
    $tables = $db->query("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
        ->fetchAll(PDO::FETCH_COLUMN);
} catch (Throwable $e) {
    fwrite(STDERR, 'Not a readable SQLite database: ' . get_class($e) . "\n");
    exit(1);
}
$name = fn(string $s): string => preg_replace('/[^A-Za-z0-9_]/', '?', $s);
echo "# BOX2 booking-site schema (read-only inspection)\n\n";
echo '- PHP ' . PHP_VERSION . '; SQLite ' . $db->query('SELECT sqlite_version()')->fetchColumn() . "\n";
echo '- read-only open: ' . ($flags ? 'yes (SQLITE_OPEN_READONLY)' : 'query_only pragma (PHP < 8.1)') . "\n\n";
echo "| Table | Columns |\n|---|---|\n";
foreach ($tables as $t) {
    $cols = $db->query('PRAGMA table_info(' . $db->quote($t) . ')')->fetchAll(PDO::FETCH_ASSOC);
    echo '| `' . $name($t) . '` | ' . implode(', ', array_map(fn($c) => $name((string)$c['name']), $cols)) . " |\n";
}
$idx = $db->query("SELECT name, tbl_name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%' ORDER BY tbl_name, name")
    ->fetchAll(PDO::FETCH_ASSOC);
echo "\n## Indexes\n\n" . ($idx ? implode("\n", array_map(fn($i) => '- `' . $name($i['tbl_name']) . '`: `' . $name($i['name']) . '`', $idx)) : '- none') . "\n";
echo "\n## Applied migrations\n\n";
if (in_array('schema_migrations', $tables, true)) {
    $versions = $db->query('SELECT version FROM schema_migrations ORDER BY version')->fetchAll(PDO::FETCH_COLUMN);
    echo $versions ? implode("\n", array_map(fn($v) => '- `' . preg_replace('/[^A-Za-z0-9_.-]/', '?', (string)$v) . '`', $versions)) . "\n" : "- none recorded\n";
} else {
    echo "- no schema_migrations table: this is not the PR #5 schema\n";
}
