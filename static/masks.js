(() => {
	"use strict";

	// Máscara adaptativa de CPF/CNPJ para formulários sem seletor de pessoa.
	// Os campos de cliente usam clients.js, que já define o tipo (PF/PJ).
	const digits = (value) => (value || "").replace(/\D+/g, "");

	function formatDocument(value) {
		const d = digits(value).slice(0, 14);
		if (d.length <= 11) {
			if (d.length <= 3) return d;
			if (d.length <= 6) return `${d.slice(0, 3)}.${d.slice(3)}`;
			if (d.length <= 9) return `${d.slice(0, 3)}.${d.slice(3, 6)}.${d.slice(6)}`;
			return `${d.slice(0, 3)}.${d.slice(3, 6)}.${d.slice(6, 9)}-${d.slice(9)}`;
		}
		if (d.length <= 12) return `${d.slice(0, 2)}.${d.slice(2, 5)}.${d.slice(5, 8)}/${d.slice(8)}`;
		return `${d.slice(0, 2)}.${d.slice(2, 5)}.${d.slice(5, 8)}/${d.slice(8, 12)}-${d.slice(12)}`;
	}

	function apply(input) {
		input.value = formatDocument(input.value);
	}

	document.querySelectorAll('[data-mask="document"]').forEach((input) => {
		input.addEventListener("input", () => apply(input));
		input.addEventListener("blur", () => apply(input));
		if (input.value) apply(input);
	});
})();
