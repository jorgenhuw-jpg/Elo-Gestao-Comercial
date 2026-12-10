/* O navegador recolhe itens; regras, estoque e cálculos permanecem no servidor. */
document.addEventListener('DOMContentLoaded', () => {
  const form=document.getElementById('saleForm');
  if(!form)return;
  const byId=id=>document.getElementById(id);
  const cart=new Map();
  let timer;
  let gatewayButton=null;
  let submitting=false;

  const basket=()=>[...cart].map(([id,item])=>({id:Number(id),qty:Number(item.qty)}));
  const showError=message=>{const box=byId('previewError');if(box)box.textContent=message;};
  const csrfToken=()=>{const meta=document.querySelector('meta[name="csrf-token"]');return meta?meta.content:'';};

  function draw(){
    const body=byId('basket');
    if(!body)return;
    body.replaceChildren();
    if(!cart.size){
      body.innerHTML='<tr><td colspan="3" class="text-secondary text-center py-4">A venda ainda não tem itens.</td></tr>';
      if(byId('items'))byId('items').value='[]';
      if(byId('subtotal'))byId('subtotal').textContent='—';
      if(byId('total'))byId('total').textContent='—';
      return;
    }
    for(const [id,item] of cart){
      const tr=document.createElement('tr');
      const name=document.createElement('td');name.textContent=item.name;
      const qty=document.createElement('td');
      const input=document.createElement('input');
      input.className='form-control form-control-sm';input.type='number';input.step='1';
      input.min='1';input.max=item.stock;input.value=item.qty;
      input.setAttribute('aria-label','Quantidade de '+item.name);
      input.addEventListener('change',()=>{item.qty=Number(input.value);draw();});
      qty.append(input);
      const action=document.createElement('td');
      const remove=document.createElement('button');
      remove.type='button';remove.className='btn btn-sm btn-outline-secondary';remove.textContent='Remover';
      remove.addEventListener('click',()=>{cart.delete(id);draw();});
      action.append(remove);
      tr.append(name,qty,action);body.append(tr);
    }
    const items=basket();
    if(byId('items'))byId('items').value=JSON.stringify(items);
    clearTimeout(timer);timer=setTimeout(()=>preview(items),120);
  }

  async function preview(items){
    try{
      const res=await fetch('/sales/preview',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrfToken()},body:JSON.stringify({items,discount:byId('discount').value})});
      const data=await res.json();
      if(!res.ok)throw new Error(data.error);
      byId('subtotal').textContent=data.subtotal;byId('total').textContent=data.total;
      showError('');
      const first=document.querySelector('.pay-amount');
      if(first&&!first.dataset.touched)first.value=(data.total_cents/100).toFixed(2).replace('.',',');
    }catch(error){showError(error.message);}
  }

  function initBasket(){
    const select=byId('product'), add=byId('add'), discount=byId('discount');
    if(!select||!add||!discount)return;
    add.addEventListener('click',()=>{
      const opt=select.selectedOptions[0];
      if(!opt||!opt.value)return;
      const old=cart.get(opt.value);
      cart.set(opt.value,{name:opt.dataset.name,stock:Number(opt.dataset.stock),qty:old?old.qty+1:1});
      select.value='';draw();
    });
    discount.addEventListener('input',draw);
  }

  function initOrderBasket(){
    const field=byId('orderItemsJson');
    if(!field||!field.value)return;
    try{
      for(const item of JSON.parse(field.value)){
        cart.set(String(item.id),{name:item.name,stock:Number(item.stock),qty:Number(item.qty)});
      }
      draw();
    }catch(error){
      showError('Não foi possível carregar os itens do pedido.');
    }
  }

  function initPayments(){
    const addPayment=byId('addPayment'), payments=byId('payments');
    if(!addPayment||!payments)return;
    addPayment.addEventListener('click',()=>{
      const row=document.createElement('div');
      row.className='row g-2 mb-2 payment-row';
      row.innerHTML='<div class="col-6"><select class="form-select" name="method[]"><option value="DINHEIRO">Dinheiro</option><option value="PIX">Pix</option><option value="DEBITO">Cartão débito</option><option value="CREDITO">Cartão crédito</option></select></div><div class="col-5"><input class="form-control pay-amount" name="amount[]" inputmode="decimal" placeholder="Valor" required></div><div class="col-1"><button type="button" class="btn btn-outline-secondary" aria-label="Remover pagamento">×</button></div>';
      row.querySelector('button').addEventListener('click',()=>row.remove());
      payments.append(row);
    });
    payments.addEventListener('input',event=>{
      if(event.target.classList.contains('pay-amount'))event.target.dataset.touched='1';
    });
  }

  function initGateway(){
    const payments=byId('payments');
    if(!payments)return;
    const panel=document.createElement('section');
    panel.className='border-top mt-4 pt-3';
    panel.setAttribute('aria-label','Pagamento online');
    const title=document.createElement('h3');
    title.className='h6';title.textContent='Checkout online';
    const controls=document.createElement('div');
    controls.className='row g-2';
    const providerField=document.createElement('div');
    providerField.className='col-7';
    const providerLabel=document.createElement('label');
    providerLabel.className='form-label';providerLabel.htmlFor='gatewayProvider';providerLabel.textContent='Provedor';
    const providerSelect=document.createElement('select');
    providerSelect.className='form-select';providerSelect.id='gatewayProvider';providerSelect.disabled=true;
    providerSelect.add(new Option('Nenhum gateway ativo',''));
    providerField.append(providerLabel,providerSelect);
    const methodField=document.createElement('div');
    methodField.className='col-5';
    const methodLabel=document.createElement('label');
    methodLabel.className='form-label';methodLabel.htmlFor='gatewayMethod';methodLabel.textContent='Meio';
    const methodSelect=document.createElement('select');
    methodSelect.className='form-select';methodSelect.id='gatewayMethod';
    methodSelect.add(new Option('Pix','PIX'));
    methodSelect.add(new Option('Crédito à vista','CREDITO'));
    methodField.append(methodLabel,methodSelect);
    controls.append(providerField,methodField);
    gatewayButton=document.createElement('button');
    gatewayButton.type='submit';
    gatewayButton.className='btn btn-outline-primary w-100 mt-2';
    gatewayButton.textContent='Continuar para pagamento';
    gatewayButton.disabled=true;
    panel.append(title,controls,gatewayButton);
    payments.after(panel);
    fetch('/payments/providers').then(response=>response.ok?response.json():Promise.reject()).then(data=>{
      const labels={MERCADO_PAGO:'Mercado Pago',PAGBANK:'PagBank',ASAAS:'Asaas',STRIPE:'Stripe',PAGARME:'Pagar.me'};
      for(const provider of data.providers||[])providerSelect.add(new Option(labels[provider]||provider,provider));
      providerSelect.disabled=providerSelect.options.length<2;
      gatewayButton.disabled=providerSelect.disabled;
    }).catch(()=>{});
    providerSelect.addEventListener('change',()=>{
      gatewayButton.disabled=!providerSelect.value;
    });
  }

  function initSubmit(){
    const orderButton=byId('saveOrder');
    form.addEventListener('submit',event=>{
      const submitter=event.submitter;
      if(submitting){event.preventDefault();return;}
      if(orderButton&&submitter===orderButton){
        if(!cart.size){event.preventDefault();showError('Adicione um produto antes de gerar o pedido.');return;}
        // formaction="/orders/new" envia o formulário direto para o servidor.
        byId('items').value=JSON.stringify(basket());
        submitting=true;
        return;
      }
      if(gatewayButton&&submitter===gatewayButton){
        event.preventDefault();
        if(!cart.size){showError('Adicione um produto antes de iniciar o pagamento.');return;}
        const providerSelect=byId('gatewayProvider'), methodSelect=byId('gatewayMethod');
        if(!providerSelect.value){showError('Configure um gateway para esta empresa.');return;}
        form.querySelectorAll('[name="method[]"],[name="amount[]"]').forEach(field=>{field.disabled=true;});
        for(const [name,value] of [['provider',providerSelect.value],['gateway_method',methodSelect.value]]){
          let hidden=form.querySelector(`[data-gateway-field="${name}"]`);
          if(!hidden){hidden=document.createElement('input');hidden.type='hidden';hidden.name=name;hidden.dataset.gatewayField=name;form.append(hidden);}
          hidden.value=value;
        }
        submitting=true;
        form.action='/payments/checkout';
        form.submit();
        return;
      }
      form.action='/sales/complete';
      form.querySelectorAll('[name="method[]"],[name="amount[]"]').forEach(field=>{field.disabled=false;});
      form.querySelectorAll('[data-gateway-field]').forEach(field=>field.remove());
      if(!cart.size){event.preventDefault();showError('Adicione um produto antes de finalizar.');return;}
      submitting=true;
    });
  }

  // Cada bloco é independente: uma falha em um recurso não desliga os demais.
  for(const step of [initBasket,initOrderBasket,initPayments,initGateway,initSubmit]){
    try{step();}catch(error){
      console.error('PDV:',error);
      showError('Não foi possível preparar toda a tela. Recarregue a página.');
    }
  }
});
