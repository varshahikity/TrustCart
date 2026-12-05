def notify(db, user_id, message, link=None):
    db.execute("INSERT INTO notifications (user_id, message, link) VALUES (?,?,?)", (user_id, message, link))


def notify_admins(db, message, link=None):
    for row in db.execute("SELECT id FROM users WHERE role='admin' AND status='active'").fetchall():
        notify(db, row["id"], message, link)


def unread_count(db, user_id):
    return db.execute("SELECT COUNT(*) FROM notifications WHERE user_id=? AND is_read=0", (user_id,)).fetchone()[0]
