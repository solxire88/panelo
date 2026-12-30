/**
 * Sends every form submission to the pipeline receiver, signed (brief sections 8.1 and 8.3).
 *
 * Setup, once per form:
 *  1. In the form: Extensions > Apps Script, paste this file.
 *  2. Project Settings > Script Properties: add ENDPOINT (https://<hooks host>/hooks/<instance>) and
 *     SHARED_SECRET (the content of secrets/<instance>_webhook_secret). Never put the secret in this file.
 *  3. Run installTrigger() once and accept the permissions.
 *
 * Answers are keyed by question TITLE (the survey YAML maps titles). The response id and an event id
 * generated once per submission are sent, and the event id is reused on every retry, so the receiver
 * stores a submission once.
 */

const MAX_ATTEMPTS = 4;

function installTrigger() {
  const form = FormApp.getActiveForm();
  ScriptApp.getProjectTriggers()
    .filter((t) => t.getHandlerFunction() === 'onFormSubmit')
    .forEach((t) => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('onFormSubmit').forForm(form).onFormSubmit().create();
}

function onFormSubmit(event) {
  const response = event.response;
  const answers = {};
  response.getItemResponses().forEach((item) => {
    const value = item.getResponse();
    answers[item.getItem().getTitle()] = Array.isArray(value) ? value.join(', ') : String(value);
  });
  send({
    formId: event.source.getId(),
    responseId: response.getId(),
    eventId: Utilities.getUuid(),
    submittedAt: response.getTimestamp().toISOString(),
    answers: answers,
  });
}

function send(payload) {
  const properties = PropertiesService.getScriptProperties();
  const endpoint = properties.getProperty('ENDPOINT');
  const secret = properties.getProperty('SHARED_SECRET');
  if (!endpoint || !secret) {
    throw new Error('Set the ENDPOINT and SHARED_SECRET script properties.');
  }
  const body = JSON.stringify(payload);
  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt++) {
    const timestamp = String(Math.floor(Date.now() / 1000));
    const bytes = Utilities.computeHmacSha256Signature(
      timestamp + '.' + body, secret, Utilities.Charset.UTF_8);
    const signature = bytes.map((b) => ((b + 256) % 256).toString(16).padStart(2, '0')).join('');
    let status = 0;
    try {
      status = UrlFetchApp.fetch(endpoint, {
        method: 'post',
        contentType: 'application/json; charset=utf-8',
        payload: body,
        headers: { 'X-Timestamp': timestamp, 'X-Signature': 'sha256=' + signature },
        muteHttpExceptions: true,
      }).getResponseCode();
    } catch (error) {
      status = 0; // network error: retry
    }
    if (status === 202) return;
    if (status >= 400 && status < 500 && status !== 429) break; // our fault: retrying cannot help
    Utilities.sleep(2000 * Math.pow(2, attempt - 1));
  }
  // No answer content in the log. The nightly reconciliation picks the response up.
  console.error('delivery failed for event ' + payload.eventId);
}
