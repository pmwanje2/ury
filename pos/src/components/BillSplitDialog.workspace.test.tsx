import * as seatsApi from "../lib/seat-names";
import {fireEvent, render, screen} from '@testing-library/react';
import {expect, it, vi} from 'vitest';
import BillSplitDialog from './BillSplitDialog';
import {initI18n} from '../i18n';
import {formatCurrency} from '@ury/core';

async function setup() {
  await initI18n('en');
  const single = vi.fn(), multi = vi.fn();
  render(<BillSplitDialog open invoiceName="INV" currency="UGX" onOpenChange={vi.fn()} onConfirm={single} onConfirmMulti={multi}
    items={['Chicken','Rice'].map((name,i)=>({name,item_name:name,rate:49000,amount:49000,qty:1,custom_is_shareable:1-i}))}/>);
  return {single,multi};
}
it.each([['½',2],['⅓',3],['¼',4]] as const)('submits exact %s shares', async (glyph,d) => {
  const {single,multi} = await setup();
  const pills = screen.getAllByRole('button',{name:glyph});
  expect(pills[1]).toBeDisabled();
  fireEvent.click(pills[0]);
  fireEvent.click(screen.getByRole('button',{name:/confirm split/i}));
  const move = {name:'Chicken',qty:Math.floor(10000/d)/10000,share:'1/'+d};
  if(d===2) expect(single).toHaveBeenCalledWith(expect.objectContaining({itemsToMove:[move]}));
  else expect(multi).toHaveBeenCalledWith({mode:'manual',splits:Array.from({length:d-1},()=>[move])});
});
it('moves one serving on tap and updates the original check',async()=>{
  await setup();
  expect(document.querySelector('input[step="0.0001"]')).toBeNull();
  expect(screen.queryByText('Split to a named check')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:/1 × Chicken/}));
  expect(document.querySelector('[aria-live="polite"]')).toHaveTextContent(formatCurrency(49000,'UGX'));
  expect(screen.getByRole('spinbutton',{name:/Chicken/})).toHaveAttribute('step','1');
});
it('moves through tabs in RTL and previews rounding only for thirds',async()=>{
  await setup();
  const tabs=screen.getAllByRole('tab');
  expect(tabs.map(tab=>tab.id)).toEqual(['split-manual','split-by_seat','split-even']);
  document.dir='rtl';
  try {
    fireEvent.keyDown(tabs[0],{key:'ArrowRight'});
    expect(tabs[2]).toHaveFocus();
    expect(screen.queryByText(/rounding/i)).toBeNull();
    fireEvent.change(screen.getByRole('spinbutton'),{target:{value:'3'}});
    expect(screen.getByText(formatCurrency(32668,'UGX'))).toBeVisible();
    expect(screen.getAllByText(formatCurrency(32666,'UGX'))).toHaveLength(2);
    expect(screen.getByText(/rounding/i)).toHaveTextContent('+2');
    fireEvent.keyDown(tabs[2],{key:'Home'});
    expect(tabs[0]).toHaveFocus();
    fireEvent.keyDown(tabs[0],{key:'End'});
    expect(tabs[2]).toHaveFocus();
  } finally { document.dir=''; }
});

it.each([false,true])('routes seat-zero items according to the sharing choice (%s)',async shared=>{
  await initI18n('en');
  const multi=vi.fn();
  render(<BillSplitDialog open invoiceName="INV" currency="UGX" onOpenChange={vi.fn()} onConfirm={vi.fn()} onConfirmMulti={multi}
    items={[0,0,1,2].map((seat,i)=>({name:String(i),item_name:'Dish '+i,amount:7,rate:7,qty:1,custom_is_shareable:i===0?1:0,custom_seat_no:seat}))}/>);
  fireEvent.click(screen.getByRole('tab',{name:/seat/i}));
  if(shared) {
    fireEvent.click(screen.getByRole('button',{name:'Share equally'}));
    expect(screen.getByText(/Stays whole/)).toBeVisible();
  }
  fireEvent.click(screen.getByRole('button',{name:'Confirm split'}));
  expect(multi).toHaveBeenCalledWith(shared?{mode:'manual',splits:[[{name:'0',qty:0.5,share:'1/2'},{name:'3',qty:1}]]}:{mode:'by_seat'});
});

it.each([false,true])('sends trimmed guest labels for the selected checks (%s)',async multiple=>{
  const {single,multi}=await setup();
  fireEvent.click(screen.getByRole('button',{name:/1 × Chicken/}));
  fireEvent.click(screen.getByRole('button',{name:'Add guest'}));
  fireEvent.change(screen.getByRole('textbox',{name:'Guest name'}),{target:{value:'  Jo  '}});
  if(multiple) fireEvent.click(screen.getAllByRole('button',{name:'⅓'})[0]);
  fireEvent.click(screen.getByRole('button',{name:'Confirm split'}));
  if(multiple) expect(multi).toHaveBeenCalledWith(expect.objectContaining({mode:'manual',guestLabels:['Jo',null]}));
  else expect(single).toHaveBeenCalledWith(expect.objectContaining({itemsToMove:[{name:'Chicken',qty:1}],guestLabel:'Jo'}));
});

vi.mock('./CustomerPicker', () => ({
  CustomerPicker: ({onChange}: {onChange: (selection: {id:string}) => void}) =>
    <button onClick={()=>onChange({id:'GUEST'})}>Select Guest</button>,
}));

it('protects the remaining third from plain taps until all shares are cleared', async () => {
  const {multi} = await setup();
  const tap = screen.getByRole('button',{name:/1 × Chicken/});
  fireEvent.click(screen.getAllByRole('button',{name:'⅓'})[0]);
  expect(tap).toBeDisabled();
  expect(tap).toHaveTextContent('⅓ × Chicken');
  expect(tap).toHaveAccessibleDescription(/clear.*share/i);
  fireEvent.click(tap);
  fireEvent.click(screen.getByText('Confirm split'));
  const part = {name:'Chicken', qty:0.3333, share:'1/3'};
  expect(multi).toHaveBeenCalledWith({mode:'manual',splits:[[part],[part]]});
});

it('restores a half share and explains check and customer validation', async () => {
  const {single} = await setup();
  const confirm = screen.getByText('Confirm split');
  expect(confirm).toBeDisabled();
  expect(screen.getByText('Each new check needs an item')).toBeVisible();
  fireEvent.click(screen.getAllByRole('button',{name:'½'})[0]);
  fireEvent.click(screen.getByRole('button',{name:/½ Share ✕/}));
  const chicken = screen.getByRole('button',{name:/1 × Chicken/});
  expect(chicken).toBeEnabled();
  fireEvent.click(chicken);
  fireEvent.click(screen.getByRole('button',{name:/Add check/i}));
  expect(confirm).toBeDisabled();
  fireEvent.click(screen.getByRole('button',{name:'Remove Check 3'}));
  expect(confirm).toBeEnabled();
  fireEvent.click(screen.getByRole('button',{name:/1 × Rice/}));
  expect(confirm).toBeDisabled();
  expect(screen.getByText(/At least one item must remain/)).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:/Return one.*Rice/}));
  fireEvent.click(screen.getByText('Add guest'));
  fireEvent.click(screen.getByRole('checkbox'));
  expect(confirm).toBeDisabled();
  expect(screen.getByText('Select a customer for the new bill')).toBeVisible();
  fireEvent.click(screen.getByText('Select Guest'));
  fireEvent.click(confirm);
  expect(single).toHaveBeenCalledWith(expect.objectContaining({customer:'GUEST'}));
});

it('supports custom share bounds, whole-unit steppers and approximate check totals', async () => {
  await initI18n('en');
  render(<BillSplitDialog open invoiceName="INV" currency="UGX" checkTotal={90} items={[
    {name:'x',item_name:'Fish',rate:25,qty:4,amount:100},
  ]} onOpenChange={vi.fn()} onConfirm={vi.fn()} onConfirmMulti={vi.fn()}/>);
  fireEvent.click(screen.getByRole('button',{name:/4 × Fish/}));
  fireEvent.click(screen.getByRole('button',{name:/Add one.*Fish/}));
  expect(screen.getByRole('spinbutton',{name:/Fish/})).toHaveValue(2);
  expect(screen.getAllByText(/Approx\. total/)[0]).toHaveTextContent(formatCurrency(45,'UGX'));
  expect(screen.getAllByText(/Items subtotal/)).toHaveLength(2);
  fireEvent.click(screen.getByText('Other…'));
  const parts = screen.getByRole('spinbutton',{name:'Share count'});
  expect(parts).toHaveClass('min-h-11');
  expect(parts).toHaveAttribute('min','2');
  expect(parts).toHaveAttribute('max','20');
  fireEvent.change(parts,{target:{value:'5'}});
  expect(screen.getAllByRole('button',{name:/1\/5 Share/})).toHaveLength(4);
});

it('loads seat names on demand and labels child checks by sorted seat', async () => {
  await initI18n('en');
  const fetchNames = vi.spyOn(seatsApi,'getCheckSeatNames').mockResolvedValue({2:'Grace',1:'Jo'});
  const multi=vi.fn();
  render(<BillSplitDialog open invoiceName="INV" currency="UGX" items={[2,0,1,3].map(seat=>({
    name:String(seat),item_name:'Food',rate:10,qty:1,amount:10,custom_seat_no:seat,
  }))} onOpenChange={vi.fn()} onConfirm={vi.fn()} onConfirmMulti={multi}/>);
  expect(fetchNames).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('tab',{name:/seat/i}));
  await screen.findByRole('heading',{name:/Grace/});
  expect(fetchNames).toHaveBeenCalledWith('INV');
  fireEvent.click(screen.getByText('Share equally'));
  fireEvent.click(screen.getByText('Confirm split'));
  expect(multi).toHaveBeenCalledWith(expect.objectContaining({guestLabels:['Grace',null]}));
});

it('describes the share restriction on a disabled pill', async () => {
  await setup();
  const riceHalf = screen.getAllByRole('button', { name: '½' })[1];
  expect(riceHalf).toBeDisabled();
  expect(riceHalf.getAttribute('aria-describedby')?.split(/\s+/)).toContain('share-restriction');
  expect(riceHalf).toHaveAccessibleDescription(/This item cannot be shared in this quantity/);
});
