const form = document.querySelector('.report-form');
const status = document.querySelector('#report-status');
const review = document.querySelector('#report-review');
const preview = document.querySelector('#report-preview');
const reviewHint = document.querySelector('#report-review-hint');
const copyButton = document.querySelector('#copy-report');
const maxLogLength = 12000;
const messages = {
  en: {
    language: 'English', manufacturer: 'Manufacturer', model: 'Exact model number',
    working: 'Controls the user reported as working', none: 'None marked',
    problem: 'What didn’t work?', comments: 'Other comments', spots: 'DX Spots or decoders',
    required: 'Please enter a value.',
    log: 'Debug log', copy: 'Copy report', copyWithLog: 'Copy report and log', copied: 'Copied.',
    paste: 'Paste the copied text into your email.',
    longLog: 'The log exceeds 12,000 characters. Copy the report and attach yac-debug.log in your email app, or shorten the pasted log and review again.',
    manualCopy: 'Automatic copy was unavailable. The text is selected. Copy it with Control+C or Command+C.',
    downloaded: 'Your browser has been asked to download the report.',
    draft: 'Send the draft from your email app. If it did not open, download the report and attach it to an email.',
  },
  de: {
    language: 'German', manufacturer: 'Hersteller', model: 'Genaue Modellbezeichnung',
    working: 'Als funktionierend gemeldete Funktionen', none: 'Keine markiert',
    problem: 'Was hat nicht funktioniert?', comments: 'Weitere Anmerkungen', spots: 'DX-Spots oder Decoder',
    required: 'Bitte geben Sie einen Wert ein.',
    log: 'Debug-Protokoll', copy: 'Bericht kopieren', copyWithLog: 'Bericht und Protokoll kopieren', copied: 'Kopiert.',
    paste: 'Fügen Sie den kopierten Text in Ihre E-Mail ein.',
    longLog: 'Das Protokoll überschreitet 12.000 Zeichen. Kopieren Sie den Bericht und hängen Sie yac-debug.log an Ihre E-Mail an, oder kürzen Sie das Protokoll und prüfen Sie den Bericht erneut.',
    manualCopy: 'Automatisches Kopieren war nicht möglich. Der Text ist markiert. Kopieren Sie ihn mit Strg+C oder Cmd+C.',
    downloaded: 'Der Browser wurde aufgefordert, den Bericht herunterzuladen.',
    draft: 'Senden Sie den Entwurf aus Ihrem E-Mail-Programm. Falls er sich nicht öffnet, laden Sie den Bericht herunter und hängen Sie ihn an eine E-Mail an.',
  },
  es: {
    language: 'Spanish', manufacturer: 'Fabricante', model: 'Modelo exacto',
    working: 'Controles que funcionaron según el usuario', none: 'Ninguno marcado',
    problem: '¿Qué no funcionó?', comments: 'Otros comentarios', spots: 'Avisos DX o decodificadores',
    required: 'Introduce un valor.',
    log: 'Registro de depuración', copy: 'Copiar el informe', copyWithLog: 'Copiar el informe y el registro', copied: 'Copiado.',
    paste: 'Pega el texto copiado en tu correo.',
    longLog: 'El registro supera los 12.000 caracteres. Copia el informe y adjunta yac-debug.log al correo, o acorta el registro pegado y revisa el informe de nuevo.',
    manualCopy: 'No se pudo copiar automáticamente. El texto está seleccionado. Cópialo con Ctrl+C o Comando+C.',
    downloaded: 'Se ha pedido al navegador que descargue el informe.',
    draft: 'Envía el borrador desde tu aplicación de correo. Si no se abrió, descarga el informe y adjúntalo a un correo.',
  },
  pl: {
    language: 'Polish', manufacturer: 'Producent', model: 'Dokładny model',
    working: 'Funkcje, które według użytkownika działały', none: 'Nie zaznaczono żadnej',
    problem: 'Co nie działało?', comments: 'Inne uwagi', spots: 'Spoty DX lub dekodery',
    required: 'Wpisz wartość.',
    log: 'Dziennik debugowania', copy: 'Kopiuj raport', copyWithLog: 'Kopiuj raport i dziennik', copied: 'Skopiowano.',
    paste: 'Wklej skopiowany tekst do wiadomości e-mail.',
    longLog: 'Dziennik przekracza 12 000 znaków. Skopiuj raport i dołącz yac-debug.log do wiadomości albo skróć wklejony dziennik i przejrzyj raport ponownie.',
    manualCopy: 'Automatyczne kopiowanie nie było możliwe. Tekst jest zaznaczony. Skopiuj go klawiszami Ctrl+C lub Command+C.',
    downloaded: 'Przeglądarka otrzymała polecenie pobrania raportu.',
    draft: 'Wyślij szkic z programu pocztowego. Jeśli się nie otworzył, pobierz raport i dołącz go do wiadomości.',
  },
};
const words = messages[document.documentElement.lang];
const swrHeading = form.querySelector('[aria-describedby="swr-hint"] legend').textContent;
const comments = [
  ['notWorking', words.problem],
  ['comments', words.comments],
  ['spots', words.spots],
];

form.addEventListener('input', () => {
  review.hidden = true;
  preview.value = '';
  status.textContent = '';
});

copyButton.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(preview.value);
    status.textContent = words.copied;
  } catch {
    preview.focus();
    preview.select();
    status.textContent = words.manualCopy;
  }
});

for (const field of [form.elements.manufacturer, form.elements.model]) {
  field.addEventListener('input', () => {
    field.setCustomValidity(field.value && !field.value.trim() ? words.required : '');
  });
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  const data = new FormData(form);
  const works = data.getAll('works');
  const lines = [
    document.title,
    `Form language: ${words.language}`,
    '',
    `${words.manufacturer}: ${data.get('manufacturer').trim()}`,
    `${words.model}: ${data.get('model').trim()}`,
    '',
    words.working,
    ...(works.length ? works.map((control) => `- ${control}`) : [words.none]),
    '',
    swrHeading,
    data.get('swr'),
  ];
  for (const [name, label] of comments) {
    const answer = data.get(name).trim();
    if (answer) lines.push('', label, answer);
  }
  const report = lines.join('\r\n') + '\r\n';
  if (event.submitter?.name === 'review') {
    const log = data.get('debugLog').trim();
    const longLog = log.length > maxLogLength;
    const includeLog = log && !longLog;
    preview.value = includeLog ? `${report}\r\n${words.log}\r\n${log}\r\n` : report;
    reviewHint.textContent = longLog ? words.longLog : words.paste;
    copyButton.textContent = includeLog ? words.copyWithLog : words.copy;
    status.textContent = '';
    review.hidden = false;
    preview.focus();
    return;
  }
  if (event.submitter?.name === 'download') {
    const url = URL.createObjectURL(new Blob([report], { type: 'text/plain;charset=utf-8' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'yac-performance-report.txt';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    status.textContent = words.downloaded;
    return;
  }
  status.textContent = words.draft;
  window.location.href = `mailto:m0ebp.gena@gmail.com?subject=YAC%20performance%20report&body=${encodeURIComponent(report)}`;
});

for (const button of form.querySelectorAll('button[type="submit"]')) {
  button.disabled = false;
}
