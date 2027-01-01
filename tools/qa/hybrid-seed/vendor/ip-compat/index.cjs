'use strict'
// Local replacement of the unmaintained vulnerable npm ip package.
// The pinned tracker imports only toString(uint32) in its disabled UDP
// tracker parser. No IP public/private classifier, DNS, I/O or other API.
function toString(value,offset=0,length=4){
  if(Number.isInteger(value)&&value>=0&&value<=0xffffffff&&offset===0&&length===4){
    return [value>>>24,(value>>>16)&255,(value>>>8)&255,value&255].join('.')
  }
  if(value instanceof Uint8Array&&(arguments.length>=3||value.length===4)&&Number.isSafeInteger(offset)&&offset>=0&&length===4&&offset+length<=value.length){
    return Array.from(value.subarray(offset,offset+4)).join('.')
  }
  throw TypeError('only explicit four-byte IPv4 is supported by local tracker shim')
}
module.exports=Object.freeze({toString})
