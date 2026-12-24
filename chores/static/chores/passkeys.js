(() => {
  const form = document.getElementById("passkey-form");
  const button = document.getElementById("start-passkey");
  const status = document.getElementById("passkey-status");
  if (!window.PublicKeyCredential || !navigator.credentials) {
    button.disabled = true;
    status.textContent = "このブラウザーではパスキーを利用できません。";
    return;
  }
  function bytes(value) {
    return Uint8Array.from(atob(value.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0));
  }
  function base64url(buffer) {
    const binary = Array.from(new Uint8Array(buffer), byte => String.fromCharCode(byte)).join("");
    return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  button.addEventListener("click", async () => {
    button.disabled = true;
    status.textContent = "";
    try {
      const options = JSON.parse(document.getElementById("passkey-options").textContent);
      options.challenge = bytes(options.challenge);
      if (options.user) options.user.id = bytes(options.user.id);
      for (const descriptor of options.excludeCredentials || []) descriptor.id = bytes(descriptor.id);
      const creating = form.dataset.operation === "create";
      const credential = creating ? await navigator.credentials.create({publicKey: options})
                                  : await navigator.credentials.get({publicKey: options});
      const response = {};
      for (const field of ["clientDataJSON", "attestationObject", "authenticatorData", "signature", "userHandle"]) {
        if (credential.response[field]) response[field] = base64url(credential.response[field]);
      }
      form.elements.credential.value = JSON.stringify({
        id: credential.id, rawId: base64url(credential.rawId), type: credential.type, response
      });
      form.requestSubmit();
    } catch {
      status.textContent = "本人確認が完了しませんでした。もう一度試すか、別の方法を選んでください。";
      button.disabled = false;
    }
  });
})();
