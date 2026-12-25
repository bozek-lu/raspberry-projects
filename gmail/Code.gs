// Pandora's mailbox (Google Apps Script in her own Gmail account, deployed as a web app).
// It only reads, and it does not know what the emails are for: pi/home/mails.py asks, sorts and uses them.
//
//   key                       needed every time (script property KEY, made once by setup())
//   list=1 [q] [days]         [{id, date, from, subject, spam}], q is any Gmail search, days 30 unless given
//   ids=a,b                   the same with "raw", the whole email with its attachments
//   neither                   the last emails with "raw" (what the bot asked for before mails.py)

function setup() {
  const key = Utilities.getUuid() + Utilities.getUuid();
  PropertiesService.getScriptProperties().setProperty('KEY', key);
  Logger.log('KEY: ' + key);
}

function doPost(e) {
  const p = e.parameter;
  const key = PropertiesService.getScriptProperties().getProperty('KEY');
  if (!key || !p.key || p.key !== key) {
    return ContentService.createTextOutput('no');
  }
  const found = p.ids ? byId(p.ids.split(',')) : search(p.q || '', Number(p.days) || 30, p.list ? 500 : 20);
  const mails = found.filter(allowed).map(function (m) {
    const mail = { id: m.getId(), date: m.getDate().toISOString(), from: m.getFrom(), subject: m.getSubject(), spam: m.getThread().isInSpam() };
    if (p.ids || !p.list) mail.raw = m.getRawContent();
    return mail;
  });
  return ContentService.createTextOutput(JSON.stringify(mails))
    .setMimeType(ContentService.MimeType.JSON);
}

// Sign-in alerts, recovery codes and forwarding codes of this account never leave it
function allowed(m) {
  return !/@accounts\.google\.com|forwarding-noreply@google\.com/i.test(m.getFrom());
}

function byId(ids) {
  return ids.slice(0, 20).map(function (id) {
    try {
      return GmailApp.getMessageById(id);
    } catch (err) {
      return null; // deleted
    }
  }).filter(Boolean);
}

function search(q, days, limit) {
  // Forwarded mail can land in spam, so look there too
  const query = (q ? '(' + q + ') ' : '') + 'in:anywhere -in:trash -in:sent -in:drafts newer_than:' + days + 'd';
  const since = Date.now() - days * 24 * 3600 * 1000;
  let messages = [];
  for (let start = 0; start < limit; start += 100) {
    const size = Math.min(100, limit - start);
    const threads = GmailApp.search(query, start, size);
    GmailApp.getMessagesForThreads(threads).forEach(function (thread) {
      messages = messages.concat(thread);
    });
    if (threads.length < size) break;
  }
  return messages.filter(function (m) {
    return m.getDate().getTime() >= since && !m.isInTrash() && !m.isDraft();
  });
}
