const form = document.querySelector('.report-form');
const status = document.querySelector('#report-status');
const messages = {
  en: {
    language: 'English', manufacturer: 'Manufacturer', model: 'Exact model number',
    working: 'Controls the user reported as working', none: 'None marked',
    problem: 'What didn’t work?', comments: 'Other comments', spots: 'DX Spots or decoders',
    required: 'Please enter a value.',
    downloaded: 'Your browser has been asked to download the report.',
    draft: 'Send the draft from your email app. If it did not open, download the report and attach it to an email.',
  },
  de: {
    language: 'German', manufacturer: 'Hersteller', model: 'Genaue Modellbezeichnung',
    working: 'Als funktionierend gemeldete Funktionen', none: 'Keine markiert',
    problem: 'Was hat nicht funktioniert?', comments: 'Weitere Anmerkungen', spots: 'DX-Spots oder Decoder',
    required: 'Bitte geben Sie einen Wert ein.',
    downloaded: 'Der Browser wurde aufgefordert, den Bericht herunterzuladen.',
    draft: 'Senden Sie den Entwurf aus Ihrem E-Mail-Programm. Falls er sich nicht öffnet, laden Sie den Bericht herunter und hängen Sie ihn an eine E-Mail an.',
  },
  es: {
    language: 'Spanish', manufacturer: 'Fabricante', model: 'Modelo exacto',
    working: 'Controles que funcionaron según el usuario', none: 'Ninguno marcado',
    problem: '¿Qué no funcionó?', comments: 'Otros comentarios', spots: 'Avisos DX o decodificadores',
    required: 'Introduce un valor.',
    downloaded: 'Se ha pedido al navegador que descargue el informe.',
    draft: 'Envía el borrador desde tu aplicación de correo. Si no se abrió, descarga el informe y adjúntalo a un correo.',
  },
  pl: {
    language: 'Polish', manufacturer: 'Producent', model: 'Dokładny model',
    working: 'Funkcje, które według użytkownika działały', none: 'Nie zaznaczono żadnej',
    problem: 'Co nie działało?', comments: 'Inne uwagi', spots: 'Spoty DX lub dekodery',
    required: 'Wpisz wartość.',
    downloaded: 'Przeglądarka otrzymała polecenie pobrania raportu.',
    draft: 'Wyślij szkic z programu pocztowego. Jeśli się nie otworzył, pobierz raport i dołącz go do wiadomości.',
  },
};
const words = messages[document.documentElement.lang];
const comments = [
  ['notWorking', words.problem],
  ['comments', words.comments],
  ['spots', words.spots],
];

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
  ];
  for (const [name, label] of comments) {
    const answer = data.get(name).trim();
    if (answer) lines.push('', label, answer);
  }
  const report = lines.join('\r\n') + '\r\n';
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
