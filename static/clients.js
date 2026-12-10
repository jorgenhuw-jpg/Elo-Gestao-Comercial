(() => {
	"use strict";

	const form = document.querySelector("[data-client-form]");
	if (!form) return;

	const $ = (id) => document.getElementById(id);
	const digits = (value) => (value || "").replace(/\D+/g, "");
	const personType = $("person_type");
	const documentInput = $("document");
	const phoneInput = $("phone");
	const sameAddress = $("delivery_same");
	const deliveryFields = $("deliveryFields");
	const documentLabel = $("documentLabel");
	const nameLabel = $("nameLabel");
	const tradeNameField = $("tradeNameField");

	function formatDocument(value, type) {
		const d = digits(value).slice(0, type === "PJ" ? 14 : 11);
		if (type === "PJ") {
			if (d.length <= 2) return d;
			if (d.length <= 5) return `${d.slice(0, 2)}.${d.slice(2)}`;
			if (d.length <= 8) return `${d.slice(0, 2)}.${d.slice(2, 5)}.${d.slice(5)}`;
			if (d.length <= 12) return `${d.slice(0, 2)}.${d.slice(2, 5)}.${d.slice(5, 8)}/${d.slice(8)}`;
			return `${d.slice(0, 2)}.${d.slice(2, 5)}.${d.slice(5, 8)}/${d.slice(8, 12)}-${d.slice(12)}`;
		}
		if (d.length <= 3) return d;
		if (d.length <= 6) return `${d.slice(0, 3)}.${d.slice(3)}`;
		if (d.length <= 9) return `${d.slice(0, 3)}.${d.slice(3, 6)}.${d.slice(6)}`;
		return `${d.slice(0, 3)}.${d.slice(3, 6)}.${d.slice(6, 9)}-${d.slice(9)}`;
	}

	function formatPhone(value) {
		const d = digits(value).slice(0, 11);
		if (!d) return "";
		if (d.length <= 2) return `(${d}`;
		if (d.length <= 6) return `(${d.slice(0, 2)}) ${d.slice(2)}`;
		if (d.length <= 10) return `(${d.slice(0, 2)}) ${d.slice(2, 6)}-${d.slice(6)}`;
		return `(${d.slice(0, 2)}) ${d.slice(2, 7)}-${d.slice(7)}`;
	}

	function formatZip(value) {
		const d = digits(value).slice(0, 8);
		return d.length > 5 ? `${d.slice(0, 5)}-${d.slice(5)}` : d;
	}

	function setStatus(element, message, kind) {
		if (!element) return;
		element.textContent = message;
		element.className = `form-text text-${kind || "secondary"}`;
	}

	function setValue(id, value, isSelect) {
		const element = $(id);
		if (!element) return;
		if (isSelect) {
			const option = Array.from(element.options).find((item) => item.value === value);
			if (option) element.value = value;
			return;
		}
		element.value = value || "";
	}

	async function lookupZip(zipInput, status, prefix) {
		const cep = digits(zipInput.value);
		if (cep.length !== 8) {
			setStatus(status, "Informe um CEP com 8 dígitos ou preencha o endereço manualmente.", "warning");
			return;
		}
		if (zipInput.dataset.lastLookup === cep || zipInput.dataset.lookupPending === cep) return;
		zipInput.dataset.lookupPending = cep;
		setStatus(status, "Consultando CEP…", "secondary");
		try {
			const response = await fetch(`/clients/cep/${cep}`, {
				headers: { Accept: "application/json" },
				credentials: "same-origin",
			});
			let data = {};
			try {
				data = await response.json();
			} catch (_error) {
				data = {};
			}
			if (digits(zipInput.value) !== cep) return;
			if (!response.ok || !data.ok) {
				delete zipInput.dataset.lastLookup;
				setStatus(
					status,
					data.message || "Não foi possível consultar o CEP. Preencha o endereço manualmente.",
					"warning",
				);
				return;
			}
			zipInput.dataset.lastLookup = cep;
			setValue(`${prefix}street`, data.street);
			setValue(`${prefix}district`, data.district);
			setValue(`${prefix}city`, data.city);
			setValue(`${prefix}state`, data.state, true);
			setStatus(status, "Endereço preenchido. Confira os dados e informe o número.", "success");
			const number = $(`${prefix}number`);
			if (number && !number.value) number.focus();
		} catch (_error) {
			delete zipInput.dataset.lastLookup;
			setStatus(
				status,
				"Serviço de CEP indisponível. Preencha o endereço manualmente.",
				"warning",
			);
		} finally {
			delete zipInput.dataset.lookupPending;
		}
	}

	function syncLabels() {
		const isPJ = personType.value === "PJ";
		documentLabel.textContent = isPJ ? "CNPJ *" : "CPF *";
		nameLabel.textContent = isPJ ? "Razão social *" : "Nome completo *";
		documentInput.maxLength = isPJ ? 18 : 14;
		tradeNameField.hidden = !isPJ;
	}

	function syncDelivery() {
		const enabled = !sameAddress.checked;
		deliveryFields.hidden = !enabled;
		deliveryFields.querySelectorAll("input, select, textarea, button").forEach((element) => {
			element.disabled = !enabled;
			if (element.dataset.required === "true") element.required = enabled;
		});
	}

	documentInput.addEventListener("input", () => {
		documentInput.value = formatDocument(documentInput.value, personType.value);
	});
	phoneInput.addEventListener("input", () => {
		phoneInput.value = formatPhone(phoneInput.value);
	});
	personType.addEventListener("change", () => {
		syncLabels();
		documentInput.value = formatDocument(documentInput.value, personType.value);
		if (personType.value === "PJ" && sameAddress.checked) {
			sameAddress.checked = false;
			syncDelivery();
		}
	});
	sameAddress.addEventListener("change", syncDelivery);

	form.querySelectorAll('input[id$="zip"]').forEach((input) => {
		input.addEventListener("input", () => {
			input.value = formatZip(input.value);
			delete input.dataset.lastLookup;
		});
		input.addEventListener("blur", () => {
			const button = form.querySelector(`[data-zip="${input.id}"]`);
			if (!button || digits(input.value).length !== 8) return;
			lookupZip(input, $(button.dataset.status), button.dataset.prefix || "");
		});
	});

	form.querySelectorAll("[data-cep-lookup]").forEach((button) => {
		button.addEventListener("click", () => {
			const input = $(button.dataset.zip);
			if (input) lookupZip(input, $(button.dataset.status), button.dataset.prefix || "");
		});
	});

	syncLabels();
	documentInput.value = formatDocument(documentInput.value, personType.value);
	phoneInput.value = formatPhone(phoneInput.value);
	form.querySelectorAll('input[id$="zip"]').forEach((input) => {
		input.value = formatZip(input.value);
	});
	syncDelivery();
})();
